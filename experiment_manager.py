"""Asynchronous experiment orchestration and supported OTBR read-only diagnostics."""
import asyncio, copy, csv, io, json, logging, tempfile, time, uuid, zipfile
from collections import deque
from datetime import datetime, timezone
from aiohttp import web, ClientSession, ClientTimeout
from experiment_config import VERSION, DEFAULT, METRICS, GROUPS, validate, paths_for, capabilities, ConfigManager
from experiment_storage import Storage, Analyzer, ExportManager, csv_text, utc
from matter_client import MatterReportListener
LOG=logging.getLogger('connectivity.experiments')
def field(obj,tag,name):return obj.get(str(tag),obj.get(name))
def normalize_neighbors(raw):
    if not isinstance(raw,list):return []
    result=[]
    for n in raw:
        if not isinstance(n,dict):continue
        row={key:field(n,tag,name) for key,tag,name in [
          ('neighbor',0,'extAddress'),('age_s',1,'age'),('rloc16',2,'rloc16'),('lqi',5,'lqi'),
          ('average_rssi',6,'averageRssi'),('last_rssi',7,'lastRssi'),('frame_error_rate_raw',8,'frameErrorRate'),
          ('is_child',13,'isChild')]}
        row['neighbor']=str(row['neighbor'])
        for key in ('last_rssi','average_rssi'):
            if row[key]==127:row[key]=None
        if row['lqi'] is not None and not 0<=row['lqi']<=3:row['lqi']=None
        row['frame_error_rate']=row['frame_error_rate_raw'] if isinstance(row['frame_error_rate_raw'],(int,float)) and 0<=row['frame_error_rate_raw']<=100 else None
        result.append(row)
    return result
class OTBRClient:
    """No container access or shell execution. Global BR values stay separate."""
    async def read(self,url):
        if not url:return dict(status='unsupported',reason='Configure a reachable OTBR REST origin. No access to ot-ctl is assumed.')
        try:
            async with ClientSession(timeout=ClientTimeout(total=5)) as client:
                for path in ('/api/node','/node'):
                    async with client.get(url+path,allow_redirects=False) as response:
                        if response.status in (401,403):return dict(status='requires_additional_permissions',reason='OTBR REST denied access.',scope='border_router')
                        if response.status==404:continue
                        response.raise_for_status();body=await response.json()
                        return dict(status='supported',scope='border_router',source='OTBR REST '+path,acquisition_timestamp=utc(),freshness='unknown',
                          reason='Global Border Router snapshot, separate from selected devices. Source measurement timestamps may be unavailable.',raw=body)
            return dict(status='unsupported',reason='Neither /api/node nor legacy /node is exposed. Enable a supported OTBR REST API.')
        except Exception as e:return dict(status='temporarily_unavailable',reason=str(e) or type(e).__name__,scope='border_router')
    @staticmethod
    def cli_report():
        return {name:dict(status='unsupported',reason='CLI not accessible across HA containers. Use an authorized external diagnostic adapter or expose a supported OTBR REST endpoint; this app never executes a container shell.')
          for name in ('neighbor table','child table','router table','counters mac','counters mle','counters ip','state','partitionid','channel')}
class ExperimentManager:
    def __init__(self,db,config_path,rpc,discover,inspect_icd,request_active,shared,url):
        self.storage=Storage(db);self.config=ConfigManager(config_path);self.rpc=rpc;self.discover=discover
        self.inspect_icd=inspect_icd;self.request_active=request_active;self.shared=shared;self.url=url
        self.exporter=ExportManager(self.storage);self.otbr=OTBRClient()
        self.run=None;self.task=None;self.buffer=deque(maxlen=2000);self.analyzers={}
        self.gate=asyncio.Event();self.gate.set();self.reserved=0;self.origin=0;self.paused_at=None
        self.paused_total=0;self.lock=asyncio.Lock();self.recorders=set();self.otbr_snapshot=None;self.report_status=None
    @property
    def active(self):return self.run is not None and self.run['state'] in ('Starting','Running','Paused')
    def elapsed(self):
        if not self.run:return 0
        if not self.active:return self.run.get('elapsed_s',0)
        return max(0,(self.paused_at or time.monotonic())-self.origin-self.paused_total)
    async def startup(self,app):
        checkpoint=self.storage.last_checkpoint();self.storage.recover()
        self.storage.retention(self.config.config['retention_days'])
        if checkpoint.get('active') and self.config.config['auto_resume']:
            try:await self.start(self.config.config,resumed_from=checkpoint.get('id'))
            except Exception as e:LOG.exception('Auto resume failed');self.config.error='Auto Resume failed: '+str(e)
    async def shutdown(self,app):
        if self.active:
            self.storage.checkpoint(dict(active=True,id=self.run['id']))
            await self.stop('Stopped','Application shutdown',preserve_checkpoint=True)
    async def start(self,c,resumed_from=None):
        async with self.lock:
            if self.active or self.shared['running']:raise ValueError('Another experiment is already active')
            c=validate(c)
            if not c['device_ids']:raise ValueError('Select at least one device')
            devices=await self.discover()
            selected=[d for d in devices if d['id'] in c['device_ids']]
            if len(selected)!=len(c['device_ids']):raise ValueError('One or more selected devices are unavailable in the Matter device inventory')
            nodes=await self.rpc('get_nodes')
            raw={str(n['node_id']):n for n in nodes}
            if c['mode']=='extended' and c['acquisition']['active']:
                for d in selected:
                    d['icd']=await self.inspect_icd(d['id'],c['timeout'])
                    if d['icd'].get('supported') is not True:raise ValueError(d['name']+': StayActiveRequest support not confirmed')
            if c['termination']=='automatic' and c['limit_kind']=='reads' and (not c['acquisition']['active'] or c['mode']=='idle'):
                raise ValueError('Read-count termination requires active Matter reads; use duration or manual termination for passive monitoring')
            self.nodes={d['id']:copy.deepcopy(raw[d['id']]) for d in selected};self.devices={d['id']:d for d in selected}
            self.run=dict(id=uuid.uuid4().hex,application_version=VERSION,schema_version=1,name=c['name'],description=c['description'],
              started_at=utc(),state='Starting',configuration=c,devices=selected,
              capabilities={d['id']:capabilities(raw[d['id']]) for d in selected},resumed_from=resumed_from,elapsed_s=0,
              recorded=c['record'],recorded_samples=0,acquired_samples=0,initial_configuration=copy.deepcopy(c))
            self.buffer.clear();self.analyzers={d['id']:Analyzer(c['rolling_window'],c['failure_threshold']) for d in selected}
            self.reserved=0;self.reserved_samples=0;self.last_checkpoint_at=0;self.origin=time.monotonic();self.paused_total=0;self.paused_at=None;self.gate.set();self.otbr_snapshot=None;self.report_status=None
            self.storage.save_run(self.run);self.storage.checkpoint(dict(active=True,id=self.run['id']))
            self.storage.event(self.run['id'],'start','Experiment started',dict(resumed_from=resumed_from))
            self.shared['framework_active']=True;self.task=asyncio.create_task(self.execute())
            LOG.info('experiment_started %s devices=%s',self.run['id'],c['device_ids'])
            return self.run
    def store(self,row):
        self.run['acquired_samples']+=1
        self.buffer.append(row);self.analyzers[row['node_id']].add(row)
        if self.run['configuration']['record']:
            self.storage.add(self.run['id'],row);self.run['recorded_samples']+=1
        if time.monotonic()-self.last_checkpoint_at>=1:
            self.run['elapsed_s']=self.elapsed();self.storage.save_run(self.run);self.last_checkpoint_at=time.monotonic()
    def sample(self,node_id,raw,source,started,seq,ok=True,error=None,timeout=False,elapsed=None,actual=None,delay=None):
        c=self.run['configuration'];now=utc();offset=self.elapsed()
        values={};neighbors=[];routes=None
        for path,value in raw.items():
            ep,cluster,attr=map(int,path.split('/'))
            if cluster==53:
                if attr==7:neighbors=normalize_neighbors(value)
                if attr==8:routes=value
                for key,m in METRICS.items():
                    if m['attribute']==attr and key not in ('minimum_rssi','maximum_rssi','rssi_std'):values[key]=value
            elif cluster==70:
                key={0:'idle_duration',1:'active_duration',2:'active_threshold',65529:'stay_supported'}.get(attr)
                if key:values[key]=3 in value if attr==65529 and isinstance(value,list) else value
        for key in ('last_rssi','average_rssi','link_quality_in','neighbor_age','frame_error_rate'):
            if neighbors:values[key]=[{ 'neighbor':n['neighbor'],'value':n.get({'link_quality_in':'lqi','neighbor_age':'age_s'}.get(key,key))} for n in neighbors]
        if neighbors:
            values['child_table']=[n for n in neighbors if n['is_child'] is True]
            values['child_age']=[dict(neighbor=n['neighbor'],value=n['age_s']) for n in neighbors if n['is_child'] is True]
        if isinstance(routes,list):
            values['link_quality_out']=[dict(neighbor=str(field(r,0,'extAddress')),value=field(r,6,'LQIOut')) for r in routes]
            values['route_cost']=[dict(neighbor=str(field(r,0,'extAddress')),value=field(r,4,'pathCost')) for r in routes]
        for group,key,lo,hi in [('mac','mac_counters',22,56),('mle','mle_counters',14,22)]:
            counters={p:v for p,v in raw.items() if p.split('/')[1]=='53' and lo<=int(p.split('/')[-1])<hi}
            if counters:values[key]=counters
        values['icd_detected']=self.devices[node_id].get('icd',{}).get('detected',False)
        if values.get('extended_address') is not None:values['extended_address']=str(values['extended_address'])
        values={k:v for k,v in values.items() if k in c['metrics']}
        measurements=[]
        freshness='cached' if source=='matter_cache' else 'unknown'
        for key,value in values.items():
            measurements.append(dict(acquisition_timestamp=now,source_timestamp=None,sample_age_s=None,source=source,
               node_id=node_id,metric_id=key,unit=METRICS[key]['unit'],value=value,
               validity='valid' if value is not None else 'unavailable',freshness=freshness,
               kind=METRICS[key]['kind'],scope='device'))
        for key,value in [('read_duration',elapsed if ok and source=='remote_read' else None),
                          ('actual_interval',actual),('scheduling_delay',delay)]:
            if key not in c['metrics']:continue
            measurements.append(dict(acquisition_timestamp=now,source_timestamp=now,sample_age_s=0,
              source='application_monotonic_clock',node_id=node_id,metric_id=key,unit=METRICS[key]['unit'],
              value=value,validity='valid' if value is not None else 'unavailable',freshness='fresh' if value is not None else 'unknown',
              kind='measured',scope='application'))
        return dict(timestamp=now,source_timestamp=None,node_id=node_id,sequence=seq,offset_s=offset,source=source,
          freshness=freshness,warmup=offset<c['warmup_seconds'],ok=ok,timeout=timeout,elapsed_ms=elapsed,
          actual_interval_s=actual,scheduling_delay_ms=delay,error=error,neighbors=neighbors,values=values,
          measurements=measurements,raw=raw,requested_paths=list(raw),conditions=copy.deepcopy(c['conditions']))
    async def collect_device(self,node_id,semaphore):
        c=self.run['configuration'];due=time.monotonic();last_started=None;last_radio=-float('inf');seq=0
        active=c['acquisition']['active'] and c['mode']!='idle'
        radio_keys=[k for k in c['metrics'] if METRICS[k]['attribute'] is not None or METRICS[k]['group']=='icd']
        diag_paths=paths_for(self.nodes[node_id],radio_keys)
        # No diagnostic reads for disabled metrics. A basic attribute is the reliability/timing probe.
        probe_needed=any(METRICS[k]['group'] in ('timing','reliability') for k in c['metrics'])
        basic=next((p for p in self.nodes[node_id].get('attributes',{}) if p.endswith('/40/2')),None)
        deadline=0;renew_at=0;attempted=False;previous_counters=None;seen_pause=self.paused_total
        while self.active:
            await self.gate.wait()
            if seen_pause!=self.paused_total:due=time.monotonic();last_started=None;seen_pause=self.paused_total
            wait=max(0,due-time.monotonic())
            if wait:await asyncio.sleep(wait)
            await self.gate.wait()
            if seen_pause!=self.paused_total:due=time.monotonic();last_started=None;seen_pause=self.paused_total
            if not self.active:return
            async with semaphore:
                if not self.active:return
                if c['termination']=='automatic' and c['limit_kind']=='reads' and self.reserved>=c['count']:return
                if self.reserved_samples>=c['max_samples']:return
                start=time.monotonic();seq+=1
                paths=[]
                if active and c['acquisition']['radio'] and diag_paths and start-last_radio>=c['radio_interval']:
                    paths=list(diag_paths);last_radio=start
                if active and probe_needed and basic and basic not in paths:paths.append(basic)
                if not paths and not c['acquisition']['cache']:
                    due=start+c['interval'];continue
                self.reserved_samples+=1
                if c['mode']=='extended' and active and (not attempted or c['renew'] and start>=renew_at):
                    attempted=True;a=self.analyzers[node_id];a.stay_attempts+=1
                    event=dict(node_id=node_id,requested_ms=c['duration_ms'])
                    try:
                        cfg={**self.devices[node_id],**c,'id':node_id,'icd':self.devices[node_id]['icd']}
                        promised,deadline,result=await self.request_active(cfg);a.stay_success+=1
                        a.latest_values.update(requested_active=c['duration_ms'],promised_active=promised)
                        event.update(promised_ms=promised,result=result);renew_at=max(start+c['interval'],deadline-min(5,promised/1000*.2))
                    except Exception as e:event['error']=str(e) or type(e).__name__;renew_at=start+max(30,c['interval'])
                    self.storage.event(self.run['id'],'stay_active','StayActiveRequest',event)
                source='remote_read' if paths else 'matter_cache';raw={};ok=True;err=None;timed=False
                if paths:self.reserved+=1
                try:
                    if paths:
                        raw=await self.rpc('read_attribute',{'node_id':int(node_id),'attribute_path':paths},c['timeout'])
                        if not isinstance(raw,dict) or not any(p in raw and raw[p] is not None for p in paths):raise RuntimeError('Requested attributes missing or null')
                    else:
                        cached=next((n for n in await self.rpc('get_nodes',timeout=c['timeout']) if str(n['node_id'])==node_id),None)
                        if cached is None:raise RuntimeError('Node missing from Matter cache')
                        raw={p:cached.get('attributes',{}).get(p) for p in diag_paths}
                except Exception as e:ok=False;err=str(e) or type(e).__name__;timed=isinstance(e,(TimeoutError,asyncio.TimeoutError)) or 'timeout' in err.lower()
                duration=(time.monotonic()-start)*1000 if paths else None
                row=self.sample(node_id,raw,source,start,seq,ok,err,timed,duration,
                  start-last_started if last_started is not None else None,max(0,(start-due)*1000))
                row['requested_paths']=paths if paths else diag_paths
                counters={int(p.split('/')[-1]):v for p,v in raw.items() if p.split('/')[1]=='53' and int(p.split('/')[-1]) in (22,33)}
                if 'retransmission_rate' in c['metrics'] and previous_counters and all(k in counters and k in previous_counters for k in (22,33)):
                    tx=counters[22]-previous_counters[22];retry=counters[33]-previous_counters[33]
                    row['values']['retransmission_rate']=100*retry/tx if tx>0 and retry>=0 else None
                    row['measurements'].append(dict(acquisition_timestamp=row['timestamp'],source_timestamp=None,sample_age_s=None,source=source,node_id=node_id,metric_id='retransmission_rate',unit='%',value=row['values']['retransmission_rate'],validity='valid' if row['values']['retransmission_rate'] is not None else 'unavailable',freshness=row['freshness'],kind='derived',scope='device'))
                if counters:previous_counters=counters
                self.store(row);last_started=start;due=start+c['interval']
                if not ok:LOG.warning('request_failed session=%s node=%s error=%s',self.run['id'],node_id,err)
    async def collect_otbr(self):
        c=self.run['configuration']
        while self.active:
            await self.gate.wait()
            self.otbr_snapshot=await self.otbr.read(c['otbr_url'])
            if c['record']:self.storage.event(self.run['id'],'otbr_snapshot','Global Border Router diagnostics',self.otbr_snapshot)
            await asyncio.sleep(c['radio_interval'])
    async def report_attribute(self,node_id,path,value):
        if not self.active or self.run['state']=='Paused' or node_id not in self.nodes:return
        c=self.run['configuration']
        if self.reserved_samples>=c['max_samples']:return
        if path not in paths_for(self.nodes[node_id],c['metrics']):return
        self.reserved_samples+=1
        self.nodes[node_id]['attributes'][path]=value
        row=self.sample(node_id,{path:value},'matter_report',time.monotonic(),self.run['acquired_samples']+1)
        self.store(row)
    async def report_state(self,status,reason):
        self.report_status=dict(status=status,reason=reason)
        self.storage.event(self.run['id'],'report_stream',reason,dict(status=status))
    async def execute(self):
        c=self.run['configuration'];workers=[];reason='Completed';error=None
        try:
            self.run['state']='Running';self.storage.save_run(self.run)
            semaphore=asyncio.Semaphore(c['concurrency'] if c['allow_concurrent'] else 1)
            workers=[asyncio.create_task(self.collect_device(node,semaphore)) for node in c['device_ids']]
            if c['acquisition']['otbr']:workers.append(asyncio.create_task(self.collect_otbr()))
            if c['acquisition']['reports']:workers.append(asyncio.create_task(MatterReportListener(self.url,self.report_attribute,self.report_state).run()))
            while self.active:
                await asyncio.sleep(.05)
                for w in workers:
                    if w.done() and not w.cancelled() and w.exception():raise w.exception()
                if c['termination']=='automatic':
                    if c['limit_kind']=='time' and self.elapsed()>=c['duration_minutes']*60:break
                    if c['limit_kind']=='reads' and self.reserved>=c['count'] and all(w.done() for w in workers[:len(c['device_ids'])]):break
                if self.reserved_samples>=c['max_samples'] and self.run['acquired_samples']>=self.reserved_samples:break
        except asyncio.CancelledError:reason=self.run.get('state','Stopped');raise
        except Exception as e:reason='Error';error=str(e) or type(e).__name__;LOG.exception('experiment_failed')
        finally:
            for w in workers:w.cancel()
            await asyncio.gather(*workers,return_exceptions=True)
            elapsed=self.elapsed()
            if self.run['state'] in ('Starting','Running','Paused'):self.run['state']=reason
            self.run.update(elapsed_s=elapsed,finished_at=utc(),error=error)
            self.shared['framework_active']=False;self.storage.save_run(self.run)
            self.storage.event(self.run['id'],'end','Experiment '+self.run['state'],dict(error=error))
            self.storage.checkpoint(dict(active=False,id=self.run['id']))
            self.storage.retention(c['retention_days'],self.run['id'])
    async def stop(self,state='Stopped',reason='Stopped by user',preserve_checkpoint=False):
        if not self.active:return
        self.run['elapsed_s']=self.elapsed();self.run['state']=state;self.run['end_reason']=reason
        if self.task and not self.task.done():
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass
        if preserve_checkpoint:self.storage.checkpoint(dict(active=True,id=self.run['id']))
    def pause(self):
        if not self.active or self.run['state']=='Paused':raise ValueError('No running experiment to pause')
        self.run['elapsed_s']=self.elapsed();self.paused_at=time.monotonic();self.run['state']='Paused';self.gate.clear()
        self.storage.save_run(self.run);self.storage.event(self.run['id'],'pause','Acquisition paused; in-flight requests may finish')
    def resume(self):
        if not self.active or self.run['state']!='Paused':raise ValueError('Experiment is not paused')
        self.paused_total+=time.monotonic()-self.paused_at;self.paused_at=None;self.run['state']='Running';self.gate.set()
        self.storage.save_run(self.run);self.storage.event(self.run['id'],'resume','Acquisition resumed')
    def summaries(self,sid=None):
        sid=sid or (self.run or {}).get('id')
        run=self.storage.run(sid) if sid else None
        if not run:return {}
        if self.run and sid==self.run['id']:analyzers=self.analyzers;offset=self.elapsed()
        else:
            c=run['configuration'];analyzers={d['id']:Analyzer(c['rolling_window'],c['failure_threshold']) for d in run['devices']}
            for row in self.storage.rows(sid):analyzers[row['node_id']].add(row)
            offset=run.get('elapsed_s',0)
            for event in self.storage.events(sid):
                data=event.get('data',{});a=analyzers.get(data.get('node_id'))
                if event['kind']=='stay_active' and a:
                    a.stay_attempts+=1;a.stay_success+=int('promised_ms' in data)
                    a.latest_values.update(requested_active=data.get('requested_ms'),promised_active=data.get('promised_ms'))
        return {node:dict(cumulative=a.summary(offset,self.storage.quantiles(sid,node)),rolling=a.rolling()) for node,a in analyzers.items()}
    def snapshot(self):
        return dict(run={**self.run,'elapsed_s':self.elapsed()} if self.run else None,
          samples=list(self.buffer),statistics=self.summaries(),events=self.storage.events(self.run['id'],limit=200) if self.run else [],
          otbr=self.otbr_snapshot,report_stream=self.report_status,storage=self.storage.usage(),buffer_limit=self.buffer.maxlen)
async def stream_export(manager,request,sid,kind):
    if kind not in ('csv','json','zip'):raise ValueError('Choose CSV, JSON, or ZIP')
    package=manager.exporter.package(sid,manager.summaries(sid),include_rows=False)
    maximum_id=manager.storage.db.execute('SELECT COALESCE(MAX(id),0) FROM framework_samples WHERE session=?',(sid,)).fetchone()[0]
    mime={'csv':'text/csv','json':'application/json','zip':'application/zip'}[kind]
    response=web.StreamResponse(headers={'Content-Type':mime,'Content-Disposition':f'attachment; filename="experiment-{sid}.{kind}"'})
    def json_rows():
        yield '['
        first=True
        for row in manager.storage.rows(sid,maximum_id=maximum_id):
            yield ('' if first else ',')+json.dumps(row,ensure_ascii=False,allow_nan=False);first=False
        yield ']'
    def csv_rows():
        first=True
        for row in manager.storage.rows(sid,maximum_id=maximum_id):
            text=csv_text([row])
            yield text if first else text.partition(chr(10))[2];first=False
        if first:yield csv_text([])
    if kind=='zip':
        manager.config.path.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryFile(dir=manager.config.path.parent) as output:
            with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
                for key,value in package.items():
                    if key=='raw_measurements':continue
                    archive.writestr(key+'.json',json.dumps(value,ensure_ascii=False,allow_nan=False))
                for filename,chunks in [('measurements.json',json_rows()),('measurements.csv',csv_rows())]:
                    with archive.open(filename,'w') as stream:
                        for index,chunk in enumerate(chunks):
                            stream.write(chunk.encode('utf-8'))
                            if index%128==0:await asyncio.sleep(0)
            output.seek(0);await response.prepare(request)
            while chunk:=output.read(65536):await response.write(chunk)
    else:
        await response.prepare(request)
        if kind=='json':
            meta={k:v for k,v in package.items() if k!='raw_measurements'}
            prefix=json.dumps(meta,ensure_ascii=False,allow_nan=False)[:-1]+',"raw_measurements":'
            await response.write(prefix.encode('utf-8'));chunks=json_rows()
        else:chunks=csv_rows()
        buffer=[];size=0
        for chunk in chunks:
            buffer.append(chunk);size+=len(chunk)
            if size>=65536:
                await response.write(''.join(buffer).encode('utf-8'));buffer=[];size=0;await asyncio.sleep(0)
        if buffer:await response.write(''.join(buffer).encode('utf-8'))
        if kind=='json':await response.write(b'}')
    await response.write_eof();return response

def routes(manager,app,command_lock):
    async def handler(request):
        try:
            op=request.match_info['operation'];body=await request.json() if request.method=='POST' else {}
            if op=='config':
                if request.method=='POST':manager.config.update(body)
                return web.json_response({**manager.config.document,'recovery_notice':manager.config.error,'metrics':METRICS,'groups':GROUPS,'version':VERSION})
            if op=='status':return web.json_response(manager.snapshot())
            if op=='history':return web.json_response(manager.storage.runs())
            if op=='start':
                if command_lock.locked():raise ValueError('A device command is in progress')
                async with command_lock:
                    return web.json_response(await manager.start(body.get('config',manager.config.config)))
            if op=='pause':manager.pause()
            elif op=='resume':manager.resume()
            elif op=='stop':await manager.stop()
            elif op=='save':
                if not manager.run:raise ValueError('No current experiment')
                manager.run['elapsed_s']=manager.elapsed();manager.storage.save_run(manager.run);manager.storage.event(manager.run['id'],'save','Experiment snapshot saved')
            elif op=='reset':
                if manager.active:raise ValueError('Stop the experiment before resetting the live statistics')
                manager.run=None;manager.analyzers={};manager.buffer.clear()
            elif op=='event':
                if not manager.run:raise ValueError('Start or load an experiment first')
                text=str(body.get('text','')).strip()
                if not text or len(text)>4000:raise ValueError('Event text must be 1-4000 characters')
                manager.storage.event(manager.run['id'],'manual',text)
            elif op=='conditions':
                if not manager.active:raise ValueError('No active experiment')
                conditions=body.get('conditions')
                test={**manager.run['configuration'],'conditions':conditions};validate(test)
                manager.run['configuration']['conditions']=copy.deepcopy(conditions)
                manager.storage.event(manager.run['id'],'conditions','Experimental conditions changed',conditions);manager.storage.save_run(manager.run)
            elif op=='load':
                if manager.active:raise ValueError('Stop the current experiment before loading history')
                run=manager.storage.run(body['id'])
                if not run:raise ValueError('Experiment not found')
                manager.run=run;manager.buffer=deque(manager.storage.rows(run['id'],2000),maxlen=2000)
                c=run['configuration'];manager.analyzers={d['id']:Analyzer(c['rolling_window'],c['failure_threshold']) for d in run['devices']}
                for row in manager.storage.rows(run['id']):manager.analyzers[row['node_id']].add(row)
            elif op=='delete':
                if manager.run and body['id']==manager.run['id'] and manager.active:raise ValueError('Stop the experiment before deleting it')
                if not manager.storage.run(body['id']):raise ValueError('Experiment not found')
                manager.storage.delete(body['id'])
                if manager.run and body['id']==manager.run['id']:manager.run=None;manager.buffer.clear();manager.analyzers={}
            elif op=='capabilities':
                nodes=await manager.rpc('get_nodes')
                return web.json_response(dict(devices={str(n['node_id']):capabilities(n) for n in nodes},otbr=await manager.otbr.read(body.get('otbr_url','')),cli=manager.otbr.cli_report()))
            elif op=='export':
                sid=request.query.get('id');kind=request.query.get('format','json')
                run=manager.storage.run(sid)
                if not run:raise ValueError('Experiment not found')
                return await stream_export(manager,request,sid,kind)
            else:raise ValueError('Unknown operation')
            return web.json_response({'ok':True})
        except (ValueError,KeyError,TypeError) as e:return web.json_response({'error':str(e)},status=400)
        except Exception as e:LOG.exception('api_failure');return web.json_response({'error':str(e) or type(e).__name__},status=502)
    reads=('config','status','history','export')
    writes=('config','start','pause','resume','stop','save','reset','event','conditions','load','delete','capabilities')
    for op in reads:app.router.add_get('/api/framework/{operation:'+op+'}',handler)
    for op in writes:app.router.add_post('/api/framework/{operation:'+op+'}',handler)
    app.on_startup.append(manager.startup);app.on_cleanup.append(manager.shutdown)
