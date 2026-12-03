import asyncio, csv, io, json, time, uuid, sqlite3, os
from datetime import datetime, timezone
from matter_commands import SDK_VERSION, catalog as command_catalog, cluster_pairs, validate_payload
from aiohttp import web, ClientSession, ClientTimeout

CONFIG = json.load(open('/data/options.json')) if os.path.exists('/data/options.json') else {}
URL = CONFIG.get('matter_url', 'ws://core-matter-server:5580/ws')
DB = sqlite3.connect('/data/experiments.sqlite' if os.path.isdir('/data') else 'experiments.sqlite')
DB.execute('CREATE TABLE IF NOT EXISTS samples (session TEXT, payload TEXT)')
DB.execute('CREATE TABLE IF NOT EXISTS runs (session TEXT PRIMARY KEY, payload TEXT)')
DB.execute('CREATE TABLE IF NOT EXISTS sleep_events (session TEXT, payload TEXT)')
DB.commit()
state = {'running': False, 'session': None, 'error': None, 'samples': [], 'sleep': {}}
task = None

async def rpc(command, args=None, timeout=15, include_server_info=False):
    mid = uuid.uuid4().hex
    server_info = {}
    async with asyncio.timeout(timeout):
        async with ClientSession(timeout=ClientTimeout(total=timeout)) as client:
            async with client.ws_connect(URL) as ws:
                await ws.send_json({'message_id':mid,'command':command,'args':args or {}})
                async for msg in ws:
                    if msg.type.name != 'TEXT':
                        continue
                    data = json.loads(msg.data)
                    if 'message_id' not in data and 'compressed_fabric_id' in data:
                        server_info = data
                        continue
                    if data.get('message_id') != mid:
                        continue
                    if 'error_code' in data or 'result' not in data:
                        raise RuntimeError(str(data.get('details',data)))
                    return (data['result'], server_info) if include_server_info else data['result']
    raise RuntimeError('Matter Server closed connection')

def icd_info(a):
    endpoints=sorted({int(p.split('/')[0]) for p in a if len(p.split('/'))==3 and p.split('/')[1]=='70'})
    if not endpoints:
        return {'detected':False,'supported':None,'endpoint':None}
    ep=next((e for e in endpoints if isinstance(a.get(f'{e}/70/65529'),list) and 3 in a[f'{e}/70/65529']),endpoints[0])
    prefix=f'{ep}/70/'
    commands=a.get(prefix+'65529')
    return {'detected':True,'endpoint':ep,'supported':3 in commands if isinstance(commands,list) else None,'accepted_commands':commands,'idle_s':a.get(prefix+'0'),'active_ms':a.get(prefix+'1'),'active_s':a.get(prefix+'1')/1000 if type(a.get(prefix+'1')) in (int,float) else None,'threshold_ms':a.get(prefix+'2'),'feature_map':a.get(prefix+'65532')}

async def inspect_icd(node_id, timeout=15):
    node=next(n for n in await rpc('get_nodes',timeout=timeout) if int(n['node_id'])==int(node_id))
    a=dict(node.get('attributes',{})); info=icd_info(a)
    if not info['detected']: return info
    ep=info['endpoint']; path=f'{ep}/70/65529'
    try:
        result=await rpc('read_attribute',{'node_id':int(node_id),'attribute_path':path},timeout)
        if not isinstance(result,dict) or not isinstance(result.get(path),list): raise RuntimeError('No valid command list returned')
        a[path]=result[path]; info=icd_info(a); info['source']='live'
    except Exception as e:
        info['source']='cached'; info['verification_error']=str(e) or type(e).__name__
    return info

async def ha_registry():
    """Read names and areas through the Supervisor; never send its token to the UI."""
    token = os.environ.get('SUPERVISOR_TOKEN')
    if not token:
        return [], {}, 'Home Assistant names and areas require the app to run under Supervisor.'
    try:
        async with asyncio.timeout(8):
            async with ClientSession(timeout=ClientTimeout(total=8)) as client:
                async with client.ws_connect('http://supervisor/core/websocket', headers={'Authorization': f'Bearer {token}'}) as ws:
                    if (await ws.receive_json()).get('type') != 'auth_required':
                        raise RuntimeError('Unexpected authentication response')
                    await ws.send_json({'type': 'auth', 'access_token': token})
                    if (await ws.receive_json()).get('type') != 'auth_ok':
                        raise RuntimeError('Authentication failed')
                    results = []
                    for mid, command in enumerate(('config/device_registry/list', 'config/area_registry/list'), 1):
                        await ws.send_json({'id': mid, 'type': command})
                        while True:
                            response = await ws.receive_json()
                            if response.get('id') == mid:
                                break
                        if not response.get('success') or not isinstance(response.get('result'), list):
                            raise RuntimeError('Registry read failed')
                        results.append(response['result'])
                    return results[0], {a['area_id']: a['name'] for a in results[1]}, None
    except Exception:
        return [], {}, 'Home Assistant names and areas unavailable. Update/rebuild the app with Home Assistant API access, then refresh devices.'


def device_list(nodes, server_info=None, registry=None, areas=None, ha_error=None):
    fabric = (server_info or {}).get('compressed_fabric_id')
    ha_devices = {}
    for device in registry or []:
        for domain, identifier in device.get('identifiers', []):
            if domain == 'matter':
                ha_devices[identifier] = device
    result=[]
    for n in nodes:
        a=n.get('attributes',{})
        paths=[p for p in a if p.split('/')[1:] == ['53','7']]
        basic=next((p for p in a if p.split('/')[1:] == ['40','2']),None)
        path=paths[0] if paths else basic
        if path:
            def reported(cluster,attribute):
                return next((value for p,value in a.items() if p.split('/')[1:]==[str(cluster),str(attribute)]),None)
            battery=reported(47,12)
            instance = f"{int(fabric):016X}-{int(n['node_id']):016X}" if fabric is not None else None
            ha = ha_devices.get(f'deviceid_{instance}-MatterNodeDevice', {}) if instance else {}
            matter_name = a.get('0/40/5') or a.get('0/40/3') or f"Node {n['node_id']}"
            result.append({
                'id': str(n['node_id']), 'name': ha.get('name_by_user') or ha.get('name') or matter_name,
                'matter_name': matter_name, 'node_label': a.get('0/40/5'),
                'manufacturer': a.get('0/40/1') or ha.get('manufacturer'),
                'product_name': a.get('0/40/3') or ha.get('model'),
                'vendor_id': a.get('0/40/2'), 'product_id': a.get('0/40/4'),
                'serial_number': a.get('0/40/15') or ha.get('serial_number'),
                'unique_id': a.get('0/40/18'),
                'hardware_version': a.get('0/40/9') if a.get('0/40/9') not in (None, '') else a.get('0/40/8'),
                'software_version': a.get('0/40/11') if a.get('0/40/11') not in (None, '') else a.get('0/40/10'),
                'operational_id': instance, 'ha_device_id': ha.get('id'),
                'area': (areas or {}).get(ha.get('area_id')),
                'ha_status': 'matched' if ha else 'unavailable' if ha_error else 'unmatched',
                'ha_error': ha_error, 'path': path, 'thread': bool(paths),
                'available': n.get('available'), 'icd': icd_info(a), 'routing_role': reported(53,1),
                'thread_extended_address': str(reported(53,63)) if reported(53,63) is not None else None,
                'device_types': [value for p,value in a.items() if p.endswith('/29/0')],
                'power_source': 'Battery' if reported(47,17) is True else 'Wired' if reported(47,9) is True else reported(47,2),
                'battery_percent': battery/2 if type(battery) is int and 0<=battery<=200 else None,
            })
    return result


async def discover_devices():
    (nodes, info), (registry, areas, error) = await asyncio.gather(
        rpc('get_nodes', include_server_info=True), ha_registry())
    return device_list(nodes, info, registry, areas, error)


IDENTITY_FIELDS = ('node_name', 'area', 'manufacturer', 'product_name', 'serial_number',
                   'unique_id', 'operational_id', 'hardware_version', 'software_version')

def field(n, tag, name):
    return n.get(str(tag), n.get(name))

def neighbors(value):
    if not isinstance(value,list): return []
    return [{'neighbor':str(field(n,0,'extAddress')), 'lqi':field(n,5,'lqi'), 'average_rssi':field(n,6,'averageRssi'), 'last_rssi':field(n,7,'lastRssi'), 'age_s':field(n,1,'age'), 'frame_error_rate_raw':field(n,8,'frameErrorRate')} for n in value if isinstance(n,dict)]

def promised_duration(result):
    if isinstance(result,dict):
        for k in ('promisedActiveDuration','PromisedActiveDuration','promised_active_duration','0'):
            v=result.get(k)
            if type(v) is int and 0<=v<=4294967295: return v
    raise RuntimeError('StayActiveResponse missing valid PromisedActiveDuration')

async def request_active(cfg):
    requested=cfg['duration_ms']; t=time.monotonic()
    result=await rpc('device_command',{'node_id':int(cfg['id']),'endpoint_id':cfg['icd']['endpoint'],'cluster_id':70,'command_name':'StayActiveRequest','payload':{'stayActiveDuration':requested}},cfg['timeout'])
    promised=promised_duration(result)
    # Conservative deadline: count from request start, not response arrival.
    return promised,t+promised/1000,result

async def compatibility(request):
    try: return web.json_response(await inspect_icd(int(request.query['id'])))
    except Exception as e: return web.json_response({'error':str(e) or type(e).__name__},status=502)

async def experiment(cfg):
    deadline=0; renew_at=0; attempted=False; seq=0
    limit_kind=cfg.get('limit_kind','reads')
    duration_s=cfg.get('duration_minutes',5)*60 if limit_kind=='time' else None
    meta=dict(state.get('experiment') or {})
    meta.update(limit_kind=limit_kind, duration_minutes=cfg.get('duration_minutes',5) if limit_kind=='time' else None,
                target_reads=cfg.get('count'), started_at=cfg.get('started_at') or datetime.now(timezone.utc).isoformat(),
                started_monotonic=time.monotonic())
    state['experiment']=meta
    reason='reads_complete'
    try:
        async with asyncio.timeout(duration_s):
            while state['running'] and (limit_kind=='time' or seq<cfg['count']):
                seq+=1
                event=None
                if cfg['mode']=='extended' and (not attempted or (cfg['renew'] and time.monotonic()>=renew_at)):
                    attempted=True
                    event={'timestamp':datetime.now(timezone.utc).isoformat(),'requested_ms':cfg['duration_ms'],'promised_ms':None,'error':None}
                    try:
                        promised,deadline,raw=await request_active(cfg)
                        event.update(promised_ms=promised,raw=raw)
                        renew_at=max(time.monotonic()+cfg['interval'],deadline-min(5,promised/1000*0.2))
                    except Exception as e:
                        event['error']=str(e) or type(e).__name__
                        renew_at=time.monotonic()+max(30,cfg['interval'])
                    state['sleep'].update(last_event=event,deadline_monotonic=deadline)
                    DB.execute('INSERT INTO sleep_events VALUES (?,?)',(state['session'],json.dumps(event))); DB.commit()
                start=time.monotonic()
                row={'timestamp':datetime.now(timezone.utc).isoformat(),'sequence':seq,'node_id':cfg['id'],'path':cfg['path'],'distance_m':cfg['distance'],'environment':cfg['environment'],'ok':False,'elapsed_ms':None,'neighbors':[],'error':None,'mode':cfg['mode'],'interval_s':cfg['interval'],'active_requested_ms':cfg['duration_ms'] if cfg['mode']=='extended' else None,'active_promised_ms':(state['sleep'].get('last_event') or {}).get('promised_ms'),'active_remaining_ms':max(0,round((deadline-time.monotonic())*1000)) if cfg['mode']=='extended' else None,'stay_active_error':(event or {}).get('error')}
                row.update({key: cfg.get('name' if key == 'node_name' else key) for key in IDENTITY_FIELDS})
                row.update(limit_kind=limit_kind, experiment_duration_s=duration_s)
                try:
                    result=await rpc('read_attribute',{'node_id':int(cfg['id']),'attribute_path':cfg['path']},cfg['timeout'])
                    if not isinstance(result,dict) or cfg['path'] not in result or result[cfg['path']] is None:
                        raise RuntimeError('Requested attribute missing or null in response')
                    row['ok']=True
                    if cfg['path'].endswith('/53/7'):
                        row['neighbors']=neighbors(result[cfg['path']])
                except Exception as e:
                    row['error']=str(e) or type(e).__name__
                row['elapsed_ms']=round((time.monotonic()-start)*1000,1)
                DB.execute('INSERT INTO samples VALUES (?,?)',(state['session'],json.dumps(row)))
                DB.commit()
                state['samples'].append(row)
                if state['running'] and (limit_kind=='time' or seq<cfg['count']):
                    await asyncio.sleep(max(0,cfg['interval']-(time.monotonic()-start)))
    except TimeoutError:
        reason='time_complete'
    except asyncio.CancelledError:
        reason='stopped'
        raise
    except Exception as error:
        state['error']=str(error) or type(error).__name__
        reason='error'
    finally:
        state['running']=False
        meta.update(finished_at=datetime.now(timezone.utc).isoformat(),finished_monotonic=time.monotonic(),end_reason=reason)
        public_meta={k:v for k,v in meta.items() if not k.endswith('_monotonic')}
        DB.execute('UPDATE runs SET payload=? WHERE session=?',(json.dumps(public_meta),state['session'])); DB.commit()

async def devices(request):
    try: return web.json_response(await discover_devices())
    except Exception as e: return web.json_response({'error':str(e) or type(e).__name__},status=502)

async def start(request):
    global task
    if (task and not task.done()) or command_lock.locked() or state.get('framework_active'):
        return web.json_response({'error': 'A test or device command is already running'}, status=409)
    try:
        c = await request.json()
        found = next(n for n in await discover_devices() if n['id'] == str(c['id']))
        limit_kind = c.get('limit_kind', 'reads' if 'count' in c else 'time')
        if limit_kind not in ('time', 'reads'):
            raise ValueError('Choose a time or read-count limit')
        cfg = {**found, 'distance': float(c['distance']), 'environment': str(c['environment'])[:120],
               'interval': float(c['interval']), 'timeout': float(c['timeout']),
               'count': int(c.get('count', 60)) if limit_kind == 'reads' else None,
               'limit_kind': limit_kind, 'duration_minutes': float(c.get('duration_minutes', 5))}
        cfg.update(mode=c.get('mode', 'polling'), duration_ms=int(c.get('duration_ms', 60000)),
                   renew=c.get('renew', False) is True)
        if cfg['mode'] not in ('polling', 'extended') or not 1000 <= cfg['duration_ms'] <= 300000:
            raise ValueError('Invalid sleep configuration')
        if not (0 <= cfg['distance'] <= 10000 and 0.5 <= cfg['interval'] <= 3600 and 2 <= cfg['timeout'] <= 120):
            raise ValueError('Parameters outside allowed range')
        if limit_kind == 'reads' and not 1 <= cfg['count'] <= 10000:
            raise ValueError('Number of reads must be 1-10000')
        if limit_kind == 'time' and not 0.01 <= cfg['duration_minutes'] <= 1440:
            raise ValueError('Duration must be 0.01-1440 minutes')
        if cfg['mode'] == 'extended':
            cfg['icd'] = await inspect_icd(cfg['id'], cfg['timeout'])
            if cfg['icd']['supported'] is not True:
                raise ValueError('StayActiveRequest not confirmed in AcceptedCommandList')
    except Exception as error:
        return web.json_response({'error': str(error) or type(error).__name__}, status=400)
    if (task and not task.done()) or command_lock.locked() or state.get('framework_active'):
        return web.json_response({'error': 'A test or device command is already running'}, status=409)
    cfg['started_at'] = datetime.now(timezone.utc).isoformat()
    session = uuid.uuid4().hex
    meta = {'id': session, 'started_at': cfg['started_at'], 'node_id': cfg['id'],
            'node_name': cfg['name'], 'area': cfg.get('area'), 'limit_kind': limit_kind,
            'duration_minutes': cfg['duration_minutes'] if limit_kind == 'time' else None,
            'target_reads': cfg['count'], 'interval_s': cfg['interval']}
    DB.execute('INSERT INTO runs VALUES (?,?)', (session, json.dumps(meta))); DB.commit()
    state.update(running=True, session=session, error=None, samples=[], experiment=meta,
                 sleep={'mode': cfg['mode'], 'icd': cfg['icd'], 'last_event': None, 'deadline_monotonic': 0})
    task = asyncio.create_task(experiment(cfg))
    return web.json_response({'session': session})

async def stop(request):
    state['running']=False
    if task and not task.done():
        task.cancel()
        try: await task
        except asyncio.CancelledError: pass
    return web.json_response({'ok':True})

async def status(request):
    sleep = dict(state['sleep'])
    sleep['remaining_ms'] = max(0, round((sleep.pop('deadline_monotonic', 0)-time.monotonic())*1000))
    experiment_info = dict(state.get('experiment', {}))
    started = experiment_info.pop('started_monotonic', None)
    finished = experiment_info.pop('finished_monotonic', None)
    if started is not None:
        elapsed = max(0, (finished if finished is not None else time.monotonic())-started)
        experiment_info['elapsed_s'] = round(elapsed, 1)
        experiment_info['remaining_s'] = (max(0, experiment_info['duration_minutes']*60-elapsed)
            if experiment_info.get('limit_kind') == 'time' and state['running'] else None)
    return web.json_response({**state, 'sleep': sleep, 'experiment': experiment_info})
async def sleep_export(request):
    sid=request.query.get('session') or state['session']; out=io.StringIO(); w=csv.DictWriter(out,fieldnames=['timestamp','requested_ms','promised_ms','error','raw']); w.writeheader()
    for (raw,) in DB.execute('SELECT payload FROM sleep_events WHERE session=? ORDER BY rowid',(sid,)): w.writerow(json.loads(raw))
    return web.Response(text=out.getvalue(),content_type='text/csv',headers={'Content-Disposition':'attachment; filename="sleep_events.csv"'})
async def sessions(request):
    runs = {sid: json.loads(raw) for sid, raw in DB.execute('SELECT session,payload FROM runs')}
    sql = '''SELECT s.session,s.payload,t.reads FROM samples s JOIN
             (SELECT session,MIN(rowid) first_row,COUNT(*) reads FROM samples GROUP BY session) t
             ON s.rowid=t.first_row'''
    for sid, raw, count in DB.execute(sql):
        row = json.loads(raw)
        runs[sid] = {**{'id': sid, 'started_at': row.get('timestamp'),
                      'node_id': row.get('node_id'), 'node_name': row.get('node_name'),
                      'limit_kind': row.get('limit_kind', 'reads')},
                     **runs.get(sid, {}), 'reads': count}
    return web.json_response(sorted(runs.values(), key=lambda run: run.get('started_at') or '', reverse=True))

async def export(request):
    sid=request.query.get('session') or state['session']
    out=io.StringIO(); cols=['session','timestamp','sequence','node_id','path','distance_m','environment','ok','elapsed_ms','error','neighbor','lqi','average_rssi','last_rssi','age_s','frame_error_rate_raw','mode','interval_s','active_requested_ms','active_promised_ms','active_remaining_ms','stay_active_error','limit_kind','experiment_duration_s',*IDENTITY_FIELDS]; w=csv.DictWriter(out,fieldnames=cols); w.writeheader()
    for (raw,) in DB.execute('SELECT payload FROM samples WHERE session=? ORDER BY rowid',(sid,)):
        r=json.loads(raw); ns=r.pop('neighbors');
        for n in ns or [{}]: w.writerow({'session':sid,**r,**n})
    return web.Response(text=out.getvalue(),content_type='text/csv',headers={'Content-Disposition':'attachment; filename="connectivity.csv"'})
async def delete_session(request):
    sid=str((await request.json()).get('session',''))
    if not sid:
        return web.json_response({'error':'Select a saved run'},status=400)
    if state['running'] and sid==state['session']:
        return web.json_response({'error':'Stop the experiment before deleting it'},status=409)
    exists=DB.execute('SELECT 1 FROM runs WHERE session=? UNION SELECT 1 FROM samples WHERE session=?',(sid,sid)).fetchone()
    if not exists:return web.json_response({'error':'Saved run not found'},status=404)
    with DB:
        for table in ('samples','sleep_events','runs'):
            DB.execute('DELETE FROM '+table+' WHERE session=?',(sid,))
    if state['session']==sid:
        state.update(session=None,samples=[],sleep={},experiment={},error=None)
    return web.json_response({'ok':True})

async def selected_node(node_id):
    return next((n for n in await rpc('get_nodes') if str(n['node_id']) == str(node_id)), None)


async def commands(request):
    try:
        node = await selected_node(request.query['id'])
        if node is None:
            raise ValueError('Device not found')
        attributes = dict(node.get('attributes', {}))
        source = 'cached'
        verification_error = None
        if request.query.get('live') == '1':
            if state['running'] or state.get('framework_active'):
                return web.json_response({'error': 'Stop the experiment before active command discovery.'}, status=409)
            paths = [f'{ep}/{cluster}/{attribute}' for ep, cluster in cluster_pairs(attributes)
                     for attribute in (65529, 65528)]
            try:
                if paths:
                    attributes.update(await rpc('read_attribute', {
                        'node_id': int(node['node_id']), 'attribute_path': paths}, 30))
                source = 'live'
            except Exception as error:
                verification_error = str(error) or type(error).__name__
        return web.json_response({'node_id': str(node['node_id']), 'source': source,
            'verification_error': verification_error, 'sdk_version': SDK_VERSION,
            'clusters': command_catalog(attributes)})
    except (KeyError, ValueError) as error:
        return web.json_response({'error': str(error)}, status=400)
    except Exception as error:
        return web.json_response({'error': str(error) or type(error).__name__}, status=502)


command_lock = asyncio.Lock()


async def execute_command(request):
    if state['running'] or state.get('framework_active'):
        return web.json_response({'error': 'Stop the experiment before sending manual commands.'}, status=409)
    if command_lock.locked():
        return web.json_response({'error': 'A device command is already in progress.'}, status=409)
    async with command_lock:
        started = time.monotonic()
        try:
            body = await request.json()
            node = await selected_node(body['id'])
            if node is None:
                raise ValueError('Device not found')
            endpoint, cluster_id, command_id = (int(body[k]) for k in ('endpoint', 'cluster_id', 'command_id'))
            cluster = next((c for c in command_catalog(node.get('attributes', {}))
                            if c['endpoint'] == endpoint and c['cluster_id'] == cluster_id), None)
            if cluster is None:
                raise ValueError('Endpoint/cluster not found on this device')
            command = next((c for c in cluster['commands'] if c['id'] == command_id), None)
            if command is None:
                raise ValueError('Command not advertised by this device or not described by the SDK')
            name = command['name'] or str(body.get('command_name', ''))
            if not name or not name.isidentifier():
                raise ValueError('An exact Matter Server command name is required for this unknown command')
            payload = body.get('payload', {})
            if not isinstance(payload, dict):
                raise ValueError('Payload must be a JSON object')
            if command['schema']:
                payload = validate_payload(command['schema'], payload)
            timeout = float(body.get('timeout', 15))
            if not 2 <= timeout <= 120:
                raise ValueError('Command timeout must be 2-120 seconds')
            timed = body.get('timed_request_timeout_ms')
            if timed in ('', None):
                timed = 1000 if command['timed'] else None
            if timed is not None:
                timed = int(timed)
                if not 1 <= timed <= 65535:
                    raise ValueError('Timed request must be 1-65535 ms')
            args = {'node_id': int(node['node_id']), 'endpoint_id': endpoint,
                    'cluster_id': cluster_id, 'command_name': name, 'payload': payload,
                    'interaction_timeout_ms': round(timeout*1000)}
            if timed is not None:
                args['timed_request_timeout_ms'] = timed
            result = await rpc('device_command', args, timeout+2)
            return web.json_response({'ok': True, 'timestamp': datetime.now(timezone.utc).isoformat(),
                'elapsed_ms': round((time.monotonic()-started)*1000, 1),
                'command_name': name, 'result': result,
                'result_json': json.dumps(result, ensure_ascii=False, indent=2)})
        except (KeyError, ValueError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400)
        except Exception as error:
            return web.json_response({'error': str(error) or type(error).__name__,
                'elapsed_ms': round((time.monotonic()-started)*1000, 1)}, status=502)

async def asset(request):
    return web.FileResponse(os.path.join(os.path.dirname(__file__), request.path.rsplit('/',1)[-1]))

async def index(request): return web.FileResponse(os.path.join(os.path.dirname(__file__),'index.html'))
app=web.Application(); app.add_routes([web.get('/',index),web.get('/app.js',asset),web.get('/help.js',asset),web.get('/style.css',asset),web.get('/icon.png',asset),web.get('/logo.png',asset),web.get('/favicon.png',asset),web.get('/api/devices',devices),web.get('/api/commands',commands),web.post('/api/command',execute_command),web.get('/api/compatibility',compatibility),web.get('/api/sleep_export',sleep_export),web.post('/api/start',start),web.post('/api/stop',stop),web.get('/api/status',status),web.get('/api/sessions',sessions),web.get('/api/export',export),web.post('/api/delete_session',delete_session)])
from experiment_manager import ExperimentManager, routes as framework_routes
framework = ExperimentManager(DB, '/data/config.json' if os.path.isdir('/data') else 'data/config.json',
    rpc, discover_devices, inspect_icd, request_active, state, URL)
framework_routes(framework, app, command_lock)
from thread_overview import install as install_overview
overview = install_overview(app, framework, rpc, state, URL)
for filename in ('framework.js','framework_charts.js','framework.css','overview.js','overview.css','thread_map.js','thread_map.css','battery.js','battery.css','commissioning.js','commissioning.css'):
    app.router.add_get('/'+filename,asset)
from protocol_app import install as install_protocols
protocols = install_protocols(app, rpc, discover_devices, state, command_lock)
from thread_map import install as install_map
network_map = install_map(app, rpc, framework, state, URL)
from thread_battery import install as install_battery
battery = install_battery(app, protocols.ha, discover_devices, DB)
from matter_commissioning import install as install_commissioning
commissioning = install_commissioning(app, rpc, discover_devices, protocols.ha, state, command_lock)
from access_control import direct_socket, install as install_access
access = install_access(app, CONFIG.get('web_password'), protocols.ha)
if __name__=='__main__': web.run_app(app,host='0.0.0.0',port=8099,sock=direct_socket())
