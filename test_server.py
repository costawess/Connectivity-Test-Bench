import json
import sqlite3
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

# Import without opening or changing a real experiments database.
with patch('sqlite3.connect', return_value=sqlite3.connect(':memory:')):
    import server


def node(node_id=1, **attributes):
    return {'node_id': node_id, 'available': True, 'attributes': {
        '0/40/1': 'IKEA', '0/40/2': 4476, '0/40/3': 'MYGGBETT',
        '0/40/5': '', '0/40/15': f'SERIAL-{node_id}',
        '0/40/18': f'UNIQUE-{node_id}', '0/40/8': 0, '0/40/10': 0,
        '0/53/7': [], **attributes}}


def registered(node_id=1, fabric=42, name='Front door', area='hall'):
    return {'id': f'ha-{node_id}-{fabric}', 'name': 'MYGGBETT',
            'name_by_user': name, 'area_id': area, 'identifiers': [
                ['matter', f'deviceid_{fabric:016X}-{node_id:016X}-MatterNodeDevice']]}


class IdentityTests(unittest.TestCase):
    def test_identical_models_use_distinct_ha_names_areas_and_serials(self):
        devices = server.device_list([node(1), node(7)], {'compressed_fabric_id': 42},
                                     [registered(), registered(7, name='Bedroom window', area='bed')],
                                     {'hall': 'Entrance', 'bed': 'Bedroom'})
        self.assertEqual([d['name'] for d in devices], ['Front door', 'Bedroom window'])
        self.assertEqual([d['area'] for d in devices], ['Entrance', 'Bedroom'])
        self.assertEqual([d['serial_number'] for d in devices], ['SERIAL-1', 'SERIAL-7'])
        self.assertEqual(devices[0]['operational_id'], '000000000000002A-0000000000000001')
        self.assertEqual(devices[0]['path'], '0/53/7')

    def test_same_node_on_another_fabric_does_not_match(self):
        device = server.device_list([node()], {'compressed_fabric_id': 42}, [registered(fabric=99)])[0]
        self.assertEqual(device['ha_status'], 'unmatched')
        self.assertEqual(device['name'], 'MYGGBETT')
        self.assertIsNone(device['ha_device_id'])

    def test_missing_fabric_never_guesses_from_node_number(self):
        device = server.device_list([node()], {}, [registered()])[0]
        self.assertEqual(device['ha_status'], 'unmatched')
        self.assertIsNone(device['operational_id'])

    def test_missing_fields_and_numeric_zero_versions(self):
        device = server.device_list([node(**{'0/40/15': None, '0/40/18': None})])[0]
        self.assertIsNone(device['serial_number'])
        self.assertIsNone(device['unique_id'])
        self.assertEqual(device['hardware_version'], 0)
        self.assertEqual(device['software_version'], 0)

    def test_ha_unavailable_keeps_matter_label_and_readability(self):
        device = server.device_list([node(**{'0/40/5': 'Kitchen contact'})],
                                    ha_error='Registry unavailable')[0]
        self.assertEqual(device['name'], 'Kitchen contact')
        self.assertEqual(device['ha_status'], 'unavailable')
        self.assertTrue(device['thread'])

    def test_basic_read_only_device_remains_supported(self):
        raw = node()
        del raw['attributes']['0/53/7']
        device = server.device_list([raw])[0]
        self.assertEqual(device['path'], '0/40/2')
        self.assertFalse(device['thread'])


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        server.DB.execute('DELETE FROM samples')
        server.DB.execute('DELETE FROM sleep_events')
        server.DB.execute('DELETE FROM runs')
        server.DB.commit()
        server.state.update(running=False, session=None, error=None, samples=[], sleep={}, experiment={})
        app = web.Application()
        app.add_routes([web.get('/api/devices', server.devices),
                        web.get('/api/export', server.export)])
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_devices_api_enriches_from_ha(self):
        with patch.object(server, 'rpc', AsyncMock(return_value=([node()], {'compressed_fabric_id': 42}))), \
             patch.object(server, 'ha_registry', AsyncMock(return_value=([registered()], {'hall': 'Entrance'}, None))):
            response = await self.client.get('/api/devices')
        self.assertEqual(response.status, 200)
        result = await response.json()
        self.assertEqual(result[0]['name'], 'Front door')
        self.assertEqual(result[0]['area'], 'Entrance')

    async def test_new_samples_export_identity_and_old_samples_still_export(self):
        cfg = server.device_list([node()], {'compressed_fabric_id': 42},
                                  [registered()], {'hall': 'Entrance'})[0]
        cfg.update(count=1, distance=1, environment='Line of sight', mode='polling',
                   duration_ms=60000, renew=False, timeout=2, interval=0.5)
        server.state.update(running=True, session='new', sleep={})
        with patch.object(server, 'rpc', AsyncMock(return_value={'0/53/7': []})):
            await server.experiment(cfg)
        response = await self.client.get('/api/export?session=new')
        import csv, io
        rows = list(csv.DictReader(io.StringIO(await response.text())))
        self.assertEqual(rows[0]['node_name'], 'Front door')
        self.assertEqual(rows[0]['serial_number'], 'SERIAL-1')
        self.assertEqual(rows[0]['area'], 'Entrance')
        legacy = {key: value for key, value in server.state['samples'][0].items()
                  if key not in server.IDENTITY_FIELDS}
        server.DB.execute('INSERT INTO samples VALUES (?,?)', ('old', json.dumps(legacy)))
        server.DB.commit()
        response = await self.client.get('/api/export?session=old')
        old_rows = list(csv.DictReader(io.StringIO(await response.text())))
        self.assertEqual(old_rows[0]['serial_number'], '')
        self.assertEqual(old_rows[0]['node_id'], '1')

    async def test_rpc_preserves_read_results_and_captures_fabric_banner(self):
        async def matter_socket(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({'compressed_fabric_id': 42, 'fabric_id': 123})
            command = await ws.receive_json()
            await ws.send_json({'message_id': command['message_id'], 'result': [node()]})
            await ws.close()
            return ws

        matter_app = web.Application()
        matter_app.router.add_get('/ws', matter_socket)
        async with TestServer(matter_app) as matter:
            with patch.object(server, 'URL', str(matter.make_url('/ws')).replace('http:', 'ws:', 1)):
                result = await server.rpc('get_nodes')
                nodes, info = await server.rpc('get_nodes', include_server_info=True)
        self.assertEqual(result[0]['node_id'], 1)
        self.assertEqual(nodes[0]['node_id'], 1)
        self.assertEqual(info['compressed_fabric_id'], 42)

    async def test_registry_authentication_and_read_only_commands(self):
        ws = MagicMock()
        ws.receive_json = AsyncMock(side_effect=[
            {'type': 'auth_required'}, {'type': 'auth_ok'},
            {'id': 1, 'success': True, 'result': [registered()]},
            {'id': 2, 'success': True, 'result': [{'area_id': 'hall', 'name': 'Entrance'}]}])
        ws.send_json = AsyncMock()
        client = MagicMock()
        client.ws_connect.return_value.__aenter__.return_value = ws
        session = MagicMock()
        session.__aenter__.return_value = client
        with patch.dict('os.environ', {'SUPERVISOR_TOKEN': 'test-token'}), \
             patch.object(server, 'ClientSession', return_value=session):
            devices, areas, error = await server.ha_registry()
        self.assertIsNone(error)
        self.assertEqual(devices[0]['name_by_user'], 'Front door')
        self.assertEqual(areas, {'hall': 'Entrance'})
        self.assertEqual([c.args[0].get('type') for c in ws.send_json.call_args_list],
                         ['auth', 'config/device_registry/list', 'config/area_registry/list'])

    async def test_registry_failure_is_nonfatal_and_does_not_expose_token(self):
        with patch.dict('os.environ', {'SUPERVISOR_TOKEN': 'secret-test-token'}), \
             patch.object(server, 'ClientSession', side_effect=RuntimeError('secret-test-token')):
            devices, areas, error = await server.ha_registry()
        self.assertEqual(devices, [])
        self.assertEqual(areas, {})
        self.assertTrue(error)
        self.assertNotIn('secret-test-token', error)


if __name__ == '__main__':
    unittest.main()
