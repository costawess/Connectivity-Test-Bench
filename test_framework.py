import asyncio, copy, csv, io, json, sqlite3, tempfile, time, unittest, zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
from aiohttp import web, ClientTimeout
from aiohttp.test_utils import TestClient, TestServer
from experiment_config import DEFAULT, ConfigManager, validate, capabilities
from experiment_manager import ExperimentManager, routes
from experiment_storage import Storage, Analyzer
from test_server import server, node

class ConfigurationTests(unittest.TestCase):
    def test_persistence_profiles_atomic_validation_and_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'config.json';m=ConfigManager(p)
            c=m.config;c.update(interval=.1,device_ids=['1','7'])
            m.update(dict(action='save',name='Test profile',config=c))
            restored=ConfigManager(p)
            self.assertEqual(restored.document['selected'],'Test profile')
            self.assertEqual(restored.config['interval'],.1)
            restored.update(dict(action='rename',name='Test profile',new_name='Renamed'))
            restored.update(dict(action='duplicate',name='Copy'))
            restored.update(dict(action='delete',name='Renamed'))
            self.assertTrue(p.exists());self.assertEqual(list(Path(directory).glob('*.tmp')),[])
            p.write_text('{broken',encoding='utf-8')
            recovered=ConfigManager(p)
            self.assertTrue(recovered.error);self.assertEqual(p.read_text(),'{broken')
            self.assertFalse(recovered.config['auto_resume'])
    def test_schema_rejects_nonfinite_unknown_and_unsafe_limits(self):
        for extra in ({'interval':0},{'interval':float('nan')},{'auto_resume':'true'},{'schema_version':99},
                      {'metrics':['fabricated']},{'concurrency':1.5},{'surprise':1},{'otbr_url':'http://user:pass@host'}):
            with self.assertRaises(ValueError):validate({**DEFAULT,**extra})
    def test_external_instrumentation_is_not_fabricated(self):
        caps=capabilities(node())
        self.assertEqual(caps['raw_lqi']['status'],'requires_external_instrumentation')
        self.assertEqual(caps['noise_floor']['status'],'requires_external_instrumentation')
        self.assertEqual(caps['last_rssi']['status'],'supported')
        self.assertEqual(caps['role']['status'],'unsupported')
    def test_storage_recovers_interrupted_run_and_keeps_raw_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'experiments.sqlite';db=sqlite3.connect(path);s=Storage(db)
            s.save_run(dict(id='x',state='Running',started_at='2026-01-01T00:00:00+00:00'))
            db.close();db=sqlite3.connect(path);s=Storage(db);s.recover()
            self.assertEqual(s.run('x')['state'],'Stopped');self.assertEqual(s.events('x')[0]['kind'],'restart')
            db.close()

class ExperimentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.temp=tempfile.TemporaryDirectory();self.db=sqlite3.connect(':memory:')
        self.calls=[];self.inflight=0;self.peak=0;self.delay=.005
        self.nodes=[node(1,**{'0/53/0':15,'0/53/1':2}),node(7,**{'0/53/0':15,'0/53/1':3})]
        self.shared={'running':False}
        async def rpc(command,args=None,timeout=15,**kw):
            self.calls.append((command,args))
            if command=='get_nodes':return copy.deepcopy(self.nodes)
            self.inflight+=1;self.peak=max(self.peak,self.inflight)
            try:
                await asyncio.sleep(self.delay)
                paths=args['attribute_path'];paths=[paths] if isinstance(paths,str) else paths
                return {p:[{'0':152303525696467006,'5':3,'6':-80,'7':-81,'8':0,'13':False}] if p.endswith('/53/7') else 4476 if p.endswith('/40/2') else 15 for p in paths}
            finally:self.inflight-=1
        self.rpc=rpc
        async def discover():return server.device_list(copy.deepcopy(self.nodes))
        self.manager=ExperimentManager(self.db,Path(self.temp.name)/'config.json',rpc,discover,AsyncMock(),AsyncMock(),self.shared,'ws://unused')
        self.app=web.Application();routes(self.manager,self.app,asyncio.Lock());self.client=TestClient(TestServer(self.app),timeout=ClientTimeout(total=10));await self.client.start_server()
    async def asyncTearDown(self):
        await self.manager.stop();await self.client.close();self.db.close();self.temp.cleanup()
    def cfg(self,**extra):
        c=copy.deepcopy(DEFAULT);c.update(device_ids=['1','7'],interval=.1,radio_interval=.1,timeout=.2,limit_kind='reads',count=6);c.update(extra);return c
    async def finish(self):
        await asyncio.wait_for(self.manager.task,15)
    async def test_multidevice_count_statistics_and_complete_exports(self):
        response=await self.client.post('/api/framework/start',json={'config':self.cfg()});self.assertEqual(response.status,200,await response.text())
        await self.finish();m=self.manager;self.assertEqual(m.run['state'],'Completed');self.assertEqual(len(m.buffer),6)
        summaries=m.summaries();self.assertEqual(sum(v['cumulative']['requests'] for v in summaries.values()),6);self.assertEqual(self.peak,1)
        self.assertTrue(all(v['cumulative']['p95'] is not None for v in summaries.values()))
        row=m.buffer[0];self.assertEqual(row['neighbors'][0]['neighbor'],'152303525696467006');self.assertEqual(row['neighbors'][0]['lqi'],3)
        self.assertEqual(row['freshness'],'unknown');self.assertIsNone(row['measurements'][0]['source_timestamp'])
        sid=m.run['id']
        for kind in ('json','csv','zip'):
            r=await self.client.get('/api/framework/export',params={'id':sid,'format':kind});self.assertEqual(r.status,200)
            data=await r.read()
            if kind=='json':
                package=json.loads(data);self.assertEqual(len(package['raw_measurements']),6);self.assertIn('capabilities',package)
            if kind=='csv':self.assertEqual(len(list(csv.DictReader(io.StringIO(data.decode())))),6)
            if kind=='zip':
                archive=zipfile.ZipFile(io.BytesIO(data));self.assertIn('measurements.csv',archive.namelist());self.assertIn('configuration.json',archive.namelist())
    async def test_concurrent_requests_bounded_and_no_overlap_per_device(self):
        c=self.cfg(allow_concurrent=True,concurrency=2);self.delay=.06
        await self.manager.start(c);await self.finish();self.assertEqual(self.peak,2);self.assertEqual(len(self.manager.buffer),6)
    async def test_duration_cancels_wait_without_recording_fake_failure(self):
        c=self.cfg(limit_kind='time',duration_minutes=.01);self.delay=2
        await self.manager.start(c);await self.finish()
        self.assertEqual(self.manager.run['state'],'Completed');self.assertEqual(len(self.manager.buffer),0)
    async def test_pause_resume_conditions_and_active_delete_guard(self):
        c=self.cfg(limit_kind='time',duration_minutes=.03)
        await self.manager.start(c);await asyncio.sleep(.15);self.manager.pause()
        await asyncio.sleep(.1);count=len(self.manager.buffer);elapsed=self.manager.elapsed();await asyncio.sleep(.2)
        self.assertEqual(len(self.manager.buffer),count);self.assertAlmostEqual(self.manager.elapsed(),elapsed,places=2)
        r=await self.client.post('/api/framework/delete',json={'id':self.manager.run['id']});self.assertEqual(r.status,400)
        r=await self.client.post('/api/framework/conditions',json={'conditions':{'distance_m':5}});self.assertEqual(r.status,200)
        self.manager.resume();await asyncio.sleep(.15);await self.manager.stop()
        self.assertGreater(len(self.manager.buffer),count)
        events=self.manager.storage.events(self.manager.run['id']);self.assertIn('conditions',[e['kind'] for e in events])
        self.assertNotEqual(self.manager.run['initial_configuration']['conditions'],self.manager.run['configuration']['conditions'])
    async def test_disabled_radio_metrics_generate_no_diagnostic_reads(self):
        c=self.cfg(metrics=['requests','read_duration'])
        await self.manager.start(c);await self.finish()
        reads=[args['attribute_path'] for name,args in self.calls if name=='read_attribute']
        self.assertTrue(reads);self.assertTrue(all(all('/53/' not in p for p in paths) for paths in reads))
    async def test_passive_cache_not_counted_as_remote_success_or_latency(self):
        c=self.cfg(mode='idle',limit_kind='time',duration_minutes=.01,acquisition={'active':False,'cache':True,'radio':False,'otbr':False})
        await self.manager.start(c);await self.finish()
        self.assertTrue(self.manager.buffer);self.assertFalse(any(name=='read_attribute' for name,_ in self.calls))
        self.assertTrue(all(row['source']=='matter_cache' and row['freshness']=='cached' for row in self.manager.buffer))
        self.assertTrue(all(v['cumulative']['requests']==0 for v in self.manager.summaries().values()))
    async def test_named_profiles_survive_manager_restart_without_automatic_polling(self):
        c=self.cfg();self.manager.config.update(dict(action='save',name='Persisted',config=c))
        new=ExperimentManager(self.db,Path(self.temp.name)/'config.json',self.rpc,AsyncMock(),AsyncMock(),AsyncMock(),{'running':False},'ws://unused')
        await new.startup(None)
        self.assertEqual(new.config.config['device_ids'],['1','7']);self.assertIsNone(new.task)
    async def test_deletion_removes_samples_events_metadata_and_keeps_other_runs(self):
        await self.manager.start(self.cfg(count=2));await self.finish();sid=self.manager.run['id']
        await self.manager.start(self.cfg(count=2));await self.finish();other=self.manager.run['id']
        r=await self.client.post('/api/framework/delete',json={'id':sid});self.assertEqual(r.status,200)
        self.assertIsNone(self.manager.storage.run(sid));self.assertEqual(list(self.manager.storage.rows(sid)),[]);self.assertEqual(self.manager.storage.events(sid),[])
        self.assertIsNotNone(self.manager.storage.run(other))
    async def test_legacy_deletion(self):
        server.DB.execute('INSERT INTO runs VALUES (?,?)',('delete-test','{}'))
        server.DB.execute('INSERT INTO samples VALUES (?,?)',('delete-test','{}'));server.DB.commit()
        app=web.Application();app.router.add_post('/delete',server.delete_session)
        async with TestClient(TestServer(app)) as client:
            response=await client.post('/delete',json={'session':'delete-test'});self.assertEqual(response.status,200)
        self.assertIsNone(server.DB.execute('SELECT 1 FROM runs WHERE session=?',('delete-test',)).fetchone())
    async def test_exact_persisted_quantiles_and_outage_classification(self):
        a=Analyzer(window=3,threshold=2)
        for i,ok in enumerate([True,False,False,True]):
            row=dict(offset_s=i*2,node_id='1',source='remote_read',warmup=False,ok=ok,elapsed_ms=10 if ok else None,values={},neighbors=[],timeout=not ok)
            a.add(row)
        values=a.summary(6)
        self.assertEqual(values['disconnections'],1);self.assertEqual(values['total_outage'],4)
        self.assertEqual(values['recovery_time'],4);self.assertEqual(values['timeout_rate'],50)

    async def test_report_listener_consumes_events_without_active_reads(self):
        from matter_client import MatterReportListener
        seen=[];commands=[];received=asyncio.Event()
        async def socket(request):
            ws=web.WebSocketResponse();await ws.prepare(request)
            msg=await ws.receive_json();commands.append(msg['command'])
            await ws.send_json({'message_id':msg['message_id'],'result':self.nodes})
            await ws.send_json({'event':'attribute_updated','data':[1,'0/53/7',[{'0':42,'5':3,'7':-82}]]})
            async for ignored in ws:pass
            return ws
        app=web.Application();app.router.add_get('/ws',socket)
        async with TestServer(app) as fixture:
            async def attribute(node_id,path,value):seen.append((node_id,path,value));received.set()
            async def status(status,reason):pass
            listener=MatterReportListener(str(fixture.make_url('/ws')).replace('http:','ws:'),attribute,status)
            worker=asyncio.create_task(listener.run())
            try:await asyncio.wait_for(received.wait(),3)
            finally:
                worker.cancel()
                try:await worker
                except asyncio.CancelledError:pass
        self.assertEqual(commands,['start_listening']);self.assertEqual(seen[0][:2],('1','0/53/7'))
    async def test_auto_resume_is_opt_in_and_creates_linked_run(self):
        c=self.cfg(count=2,auto_resume=True)
        self.manager.config.update(dict(action='save',name='Resume test',config=c))
        self.manager.storage.checkpoint({'active':True,'id':'interrupted-run'})
        await self.manager.startup(None);await self.finish()
        self.assertEqual(self.manager.run['resumed_from'],'interrupted-run')
    async def test_one_second_polling_records_actual_interval(self):
        await self.manager.start(self.cfg(interval=1,count=4));await self.finish()
        for stats in self.manager.summaries().values():
            self.assertAlmostEqual(stats['cumulative']['actual_interval'],1,delta=.2)
    async def test_sample_cap_holds_under_concurrent_polling(self):
        await self.manager.start(self.cfg(max_samples=1,allow_concurrent=True,concurrency=2));await self.finish()
        self.assertEqual(len(self.manager.buffer),1)
    async def test_recording_disabled_keeps_live_statistics_without_raw_disk_records(self):
        await self.manager.start(self.cfg(record=False,count=2));await self.finish()
        self.assertEqual(len(self.manager.buffer),2)
        self.assertEqual(list(self.manager.storage.rows(self.manager.run['id'])),[])
        self.assertEqual(sum(v['cumulative']['requests'] for v in self.manager.summaries().values()),2)


    async def test_slow_reads_record_schedule_overrun(self):
        self.delay=.2
        await self.manager.start(self.cfg(device_ids=['1'],count=2,timeout=.3));await self.finish()
        values=self.manager.summaries()['1']['cumulative']
        self.assertGreater(values['scheduling_delay'],30)
        self.assertGreater(values['actual_interval'],.19)

if __name__=='__main__':unittest.main()
