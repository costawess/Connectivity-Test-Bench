"""Map semantics and passive event-stream integration; no real devices."""
import asyncio
from collections import deque
from datetime import datetime, timezone, timedelta
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from thread_map import ThreadMap, address, topology, install


def node(nid, addr, neighbors=None, **extra):
    attrs={'0/40/3': 'Sensor '+str(nid), '0/53/63':addr, '0/53/1':3, '0/53/4':12345,
           '0/53/0':15, '0/53/64':0x1234, '0/53/7':neighbors or []}
    attrs.update(extra)
    return dict(node_id=nid, available=True, attributes=attrs)


def neighbor(addr, rssi=-55, lqi=3, **extra):
    return {'0':addr, '1':4, '5':lqi, '6':rssi-1, '7':rssi, **extra}


class TopologyTests(unittest.TestCase):
    def test_exact_64_bit_addresses_named_numeric_fields_and_bidirectional_links(self):
        a,b=0xE2E8E6501EE930D5,0xF123456789ABCDEF
        nodes,edges=topology([node(1,a,[neighbor(b)]),node(2,str(b),[{'extAddress':str(a),'lastRssi':-65,'lqi':2,'isChild':True}])])
        self.assertEqual(len(nodes),2)
        self.assertEqual(len(edges),1)
        self.assertEqual(len(edges[0]['observations']),2)
        self.assertEqual(nodes[0]['address'],'0xE2E8E6501EE930D5')
        self.assertEqual(nodes[0]['rloc16'],0x1234)
        self.assertEqual(nodes[0]['network_id'],'0x0000000000003039')
        self.assertEqual({o['rssi'] for o in edges[0]['observations']},{-55,-65})

    def test_unknown_neighbors_separate_networks_and_transport_are_not_invented(self):
        first=node(1,111,[neighbor(222),neighbor(333),neighbor(None),neighbor(0),neighbor(111)])
        other=node(2,222,[],**{'0/53/4':99999})
        wifi={'node_id':3,'available':True,'attributes':{'0/40/3':'Wi-Fi light','0/54/0':'ssid'}}
        nodes,edges=topology([first,other,wifi])
        self.assertEqual(len(edges),2)
        self.assertTrue(all('matter:2' not in (e['source'],e['target']) for e in edges))
        self.assertEqual(len([n for n in nodes if n['kind']=='neighbor']),2)
        self.assertEqual(next(n for n in nodes if n['id']=='matter:3')['transport'],'Wi-Fi')
        self.assertTrue(all('matter:3' not in (e['source'],e['target']) for e in edges))

    def test_invalid_radio_values_zero_quality_faults_and_unavailable_alerts(self):
        raw=node(1,111,[neighbor(222,rssi=127,lqi=0)],**{'0/53/62':[1],'0/47/12':100})
        raw['available']=False
        nodes,edges=topology([raw])
        self.assertEqual(len(nodes[0]['alerts']),3)
        self.assertIsNone(edges[0]['observations'][0]['rssi'])
        self.assertEqual(edges[0]['observations'][0]['lqi'],0)
        self.assertEqual(nodes[0]['battery_percent'],50)
        self.assertTrue(edges[0]['alerts'])
        for invalid in (None,True,0,-1,'bad-address',2**64,2**64-1):
            self.assertIsNone(address(invalid))


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    def monitor(self, rpc=None):
        monitor=ThreadMap(rpc or AsyncMock(return_value=[node(1,111)]),SimpleNamespace(buffer=deque(maxlen=2000)),{},'ws://unused')
        monitor.allowed={'1'}
        self.addAsyncCleanup(monitor.close)
        return monitor

    async def test_activity_is_bounded_filtered_and_payloads_are_never_returned(self):
        m=self.monitor()
        for _ in range(4100):
            await m.attribute('1','1/1026/0','SECRET_VALUE')
        await m.attribute('2','1/1026/0','OTHER_DEVICE')
        await m.attribute('1','invalid','SECRET_VALUE')
        await m.event({'node_id':1,'endpoint_id':0,'cluster_id':40,'event_id':0,'data':'SECRET_EVENT'})
        await m.attribute('1','0/53/7',[])
        with patch.object(m,'listening'):
            data=await m.report()
        activity=data['nodes'][0]['activity']
        self.assertEqual(activity['reports_60s'],4095)
        self.assertEqual(activity['events_60s'],1)
        self.assertTrue(activity['lower_bound'])
        self.assertIsNotNone(data['nodes'][0]['neighbor_updated_at'])
        self.assertLessEqual(len(m.recent),80)
        self.assertNotIn('2',m.activity)
        self.assertNotIn('SECRET',str(data))
        self.assertIn('TemperatureMeasurement.MeasuredValue',str(data))
        self.assertEqual(len(m.activity['1']),4096)
        self.assertEqual(len(data['recent']),30)

    async def test_read_counts_only_use_recent_active_attempts_not_cache_or_warmup(self):
        m=self.monitor()
        now=datetime.now(timezone.utc)
        def row(**extra):return dict(timestamp=now.isoformat(),node_id='1',source='remote_read',ok=True,**extra)
        m.manager.buffer.extend([row(),{**row(),'ok':False,'timeout':True},{**row(),'source':'matter_cache'},row(warmup=True),{**row(),'timestamp':(now-timedelta(seconds=70)).isoformat()}])
        m.shared['samples']=[dict(timestamp=now.isoformat(),node_id='1',ok=False,error='TimeoutError')]
        with patch.object(m,'listening'):
            data=await m.report()
        a=data['nodes'][0]['activity']
        self.assertEqual((a['reads_60s'],a['failures_60s'],a['timeouts_60s']),(3,2,2))
        self.assertTrue(any('failed app reads' in a['text'] for a in data['alerts']))
        self.assertEqual(m.rpc.await_args.args,('get_nodes',))

    async def test_repeated_snapshots_do_not_count_initial_cache_as_reports(self):
        m=self.monitor()
        with patch.object(m,'listening'):
            await m.report();data=await m.report()
        self.assertEqual(data['nodes'][0]['activity']['reports_60s'],0)
        self.assertEqual(m.rpc.await_count,1)
        self.assertEqual(data['recent'],[])

    async def test_event_listener_is_passive_and_cleanup_closes_it(self):
        commands=[]
        async def socket(request):
            ws=web.WebSocketResponse();await ws.prepare(request)
            message=await ws.receive_json();commands.append(message['command'])
            await ws.send_json({'message_id':message['message_id'],'result':[node(1,111)]})
            await ws.send_json({'event':'attribute_updated','data':[1,'1/1026/0',123]})
            await ws.send_json({'event':'node_event','data':{'node_id':1,'endpoint_id':0,'cluster_id':40,'event_id':0,'data':{}}})
            async for ignored in ws:pass
            return ws
        app=web.Application();app.router.add_get('/ws',socket)
        async with TestServer(app) as server:
            m=self.monitor();m.url=str(server.make_url('/ws')).replace('http:','ws:')
            await m.report()
            for _ in range(100):
                if len(m.activity.get('1',[]))==2:break
                await asyncio.sleep(.01)
            self.assertEqual(commands,['start_listening'])
            self.assertEqual(m.stream_state,'connected')
            with patch.object(m,'listening'):
                data=await m.report()
            self.assertEqual(data['nodes'][0]['activity']['reports_60s'],1)
            self.assertEqual(data['nodes'][0]['activity']['events_60s'],1)
            await m.close()
            self.assertIsNone(m.task)

    async def test_route_errors_do_not_expose_connection_secrets(self):
        app=web.Application()
        monitor=install(app,AsyncMock(side_effect=RuntimeError('token=SECRET')),SimpleNamespace(buffer=[]),{},'ws://unused')
        async with TestClient(TestServer(app)) as client:
            response=await client.get('/api/thread/map')
            self.assertEqual(response.status,502)
            self.assertNotIn('SECRET',str(await response.json()))
        self.assertIsNone(monitor.task)


if __name__=='__main__':unittest.main()
