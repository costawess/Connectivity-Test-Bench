import asyncio
import json
import time
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from test_server import node, server
import matter_commands as mc


def config(**extra):
    return {**server.device_list([node()])[0], 'count': 3, 'distance': 1,
            'environment': 'Test', 'mode': 'polling', 'duration_ms': 60000,
            'renew': False, 'timeout': 2, 'interval': 0.001, **extra}


class CommandSchemaTests(unittest.TestCase):
    def test_all_sdk_commands_have_serializable_schemas(self):
        count = 0
        for cluster_id in mc.ALL_CLUSTERS:
            for command in mc.cluster_commands(cluster_id).values():
                json.dumps(command)
                self.assertEqual(command['schema']['kind'], 'object')
                count += 1
        self.assertGreater(count, 300)

    def test_every_advertised_command_is_kept_including_unknown_vendor_commands(self):
        clusters = mc.catalog({'0/3/65529': [0, 64], '0/3/65528': [99],
                               '0/70/65529': [3], '1/4294901761/65529': [42]})
        actual = {(c['endpoint'], c['cluster_id'], cmd['id']) for c in clusters for cmd in c['commands']}
        self.assertEqual(actual, {(0, 3, 0), (0, 3, 64), (0, 70, 3), (1, 4294901761, 42)})
        self.assertIsNone(clusters[-1]['commands'][0]['schema'])

    def test_descriptor_clusters_without_command_lists_are_marked_unconfirmed(self):
        cluster = next(c for c in mc.catalog({'1/29/1': [6]}) if c['cluster_id'] == 6)
        self.assertFalse(cluster['accepted_known'])
        self.assertTrue(cluster['commands'])
        self.assertTrue(all(not c['advertised'] for c in cluster['commands']))

    def test_validation_handles_64bit_ids_base64_nullable_optional_and_nested_fields(self):
        schema = {'kind': 'object', 'fields': [
            {'name': 'id', 'kind': 'integer', 'minimum': 0},
            {'name': 'key', 'kind': 'bytes'}, {'name': 'unused', 'kind': 'string', 'optional': True},
            {'name': 'nullable', 'kind': 'integer', 'nullable': True},
            {'name': 'items', 'kind': 'array', 'items': {'kind': 'object', 'fields': [
                {'name': 'enabled', 'kind': 'boolean'}]}}]}
        result = mc.validate_payload(schema, {'id': '18446744073709551615', 'key': 'AQI=',
                         'nullable': None, 'items': [{'enabled': True}]})
        self.assertEqual(result['id'], 18446744073709551615)
        self.assertNotIn('unused', result)
        for payload in [{'id': -1}, {'id': 1, 'key': '%%%'}]:
            with self.assertRaises(ValueError):
                mc.validate_payload(schema, payload)
        with self.assertRaises(ValueError):
            mc.validate_payload({'kind': 'boolean'}, 1)
        with self.assertRaises(ValueError):
            mc.validate_payload({'kind': 'object', 'fields': []}, {'typo': 1})


class FeatureApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Match production scheduling; debug stack tracing on a network share distorts subsecond deadlines.
        asyncio.get_running_loop().set_debug(False)
        for table in ('samples', 'sleep_events', 'runs'):
            server.DB.execute(f'DELETE FROM {table}')
        server.DB.commit()
        server.state.update(running=False, session='test', error=None, samples=[], sleep={}, experiment={})
        server.task = None
        app = web.Application()
        app.add_routes([web.post('/api/start', server.start), web.post('/api/stop', server.stop),
                        web.get('/api/status', server.status), web.get('/api/sessions', server.sessions),
                        web.get('/api/commands', server.commands), web.post('/api/command', server.execute_command),
                        web.get('/api/export', server.export)])
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        if server.task and not server.task.done():
            server.task.cancel()
            try:
                await server.task
            except asyncio.CancelledError:
                pass
        await self.client.close()

    async def test_time_mode_stops_by_deadline_not_read_count(self):
        server.state['running'] = True
        cfg = config(limit_kind='time', duration_minutes=0.002, count=None, interval=0.01)
        started = time.monotonic()
        with patch.object(server, 'rpc', AsyncMock(return_value={'0/53/7': []})):
            await server.experiment(cfg)
        self.assertLess(time.monotonic()-started, 1)
        self.assertGreater(len(server.state['samples']), 1)
        self.assertFalse(server.state['running'])
        self.assertEqual(server.state['experiment']['end_reason'], 'time_complete')
        self.assertTrue(all(row['limit_kind'] == 'time' for row in server.state['samples']))

    async def test_deadline_cancels_inflight_read_without_fabricating_radio_failure(self):
        cancelled = asyncio.Event()
        async def slow_read(*args, **kwargs):
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.set()
        server.state['running'] = True
        with patch.object(server, 'rpc', side_effect=slow_read):
            await server.experiment(config(limit_kind='time', duration_minutes=0.001, count=None))
        self.assertTrue(cancelled.is_set())
        self.assertEqual(server.state['samples'], [])
        self.assertEqual(server.state['experiment']['end_reason'], 'time_complete')

    async def test_read_count_includes_failed_attempts_and_completes_exactly(self):
        server.state['running'] = True
        mock = AsyncMock(side_effect=[RuntimeError('Timeout'), {'0/53/7': []}, {'0/53/7': []}])
        with patch.object(server, 'rpc', mock):
            await server.experiment(config(limit_kind='reads', count=3))
        self.assertEqual(len(server.state['samples']), 3)
        self.assertEqual([r['ok'] for r in server.state['samples']], [False, True, True])
        self.assertEqual(server.state['experiment']['end_reason'], 'reads_complete')

    async def test_start_defaults_to_five_minutes_and_persists_readable_metadata(self):
        discovered = server.device_list([node()])
        with patch.object(server, 'discover_devices', AsyncMock(return_value=discovered)), \
             patch.object(server, 'experiment', AsyncMock()):
            response = await self.client.post('/api/start', json={
                'id': '1', 'distance': 1, 'environment': 'Test', 'interval': 1, 'timeout': 15})
            self.assertEqual(response.status, 200, await response.text())
            await server.task
        self.assertEqual(server.state['experiment']['limit_kind'], 'time')
        self.assertEqual(server.state['experiment']['duration_minutes'], 5)
        response = await self.client.get('/api/sessions')
        runs = await response.json()
        self.assertEqual(runs[0]['node_name'], 'MYGGBETT')
        self.assertTrue(runs[0]['started_at'])

    async def test_invalid_duration_is_rejected(self):
        with patch.object(server, 'discover_devices', AsyncMock(return_value=server.device_list([node()]))):
            response = await self.client.post('/api/start', json={
                'id': '1', 'distance': 1, 'environment': '', 'interval': 1, 'timeout': 15,
                'limit_kind': 'time', 'duration_minutes': 0})
        self.assertEqual(response.status, 400)
        self.assertIsNone(server.task)

    async def test_status_exposes_elapsed_remaining_but_hides_monotonic_clock(self):
        server.state.update(running=True, experiment={'limit_kind': 'time', 'duration_minutes': 5,
                                                     'started_monotonic': time.monotonic()-10})
        response = await self.client.get('/api/status')
        meta = (await response.json())['experiment']
        self.assertGreaterEqual(meta['elapsed_s'], 10)
        self.assertLessEqual(meta['remaining_s'], 290)
        self.assertNotIn('started_monotonic', meta)

    async def test_legacy_sessions_get_timestamp_node_and_read_count(self):
        raw = {'timestamp': '2026-11-30T12:00:00+00:00', 'node_id': '7', 'neighbors': []}
        server.DB.executemany('INSERT INTO samples VALUES (?,?)', [('legacy', json.dumps(raw))]*2)
        server.DB.commit()
        response = await self.client.get('/api/sessions')
        run = (await response.json())[0]
        self.assertEqual(run['id'], 'legacy')
        self.assertEqual(run['reads'], 2)
        self.assertEqual(run['node_id'], '7')
        response = await self.client.get('/api/export?session=legacy')
        self.assertEqual(response.status, 200)
        self.assertIn('experiment_duration_s', await response.text())

    async def test_discovery_reads_all_accepted_and_generated_lists_without_invoking_commands(self):
        raw = node(**{'0/3/65529': [0], '0/70/65529': [3]})
        mock = AsyncMock(side_effect=[[raw], {'0/3/65529': [0, 64], '0/3/65528': [],
                                            '0/70/65529': [3], '0/70/65528': [4]}])
        with patch.object(server, 'rpc', mock):
            response = await self.client.get('/api/commands?id=1&live=1')
        self.assertEqual(response.status, 200, await response.text())
        data = await response.json()
        cluster = next(c for c in data['clusters'] if c['cluster_id'] == 3)
        self.assertEqual([c['id'] for c in cluster['commands']], [0, 64])
        self.assertEqual(mock.call_args_list[1].args[0], 'read_attribute')
        self.assertIn('0/70/65529', mock.call_args_list[1].args[1]['attribute_path'])
        self.assertTrue(all(call.args[0] != 'device_command' for call in mock.call_args_list))

    async def test_command_timed_invoke_optional_pin_and_result(self):
        raw = node(**{'1/257/65529': [0]})
        mock = AsyncMock(side_effect=[[raw], {'status': 'ok'}])
        with patch.object(server, 'rpc', mock):
            response = await self.client.post('/api/command', json={
                'id': '1', 'endpoint': 1, 'cluster_id': 257, 'command_id': 0, 'payload': {}})
        self.assertEqual(response.status, 200, await response.text())
        args = mock.call_args_list[1].args[1]
        self.assertEqual(args['command_name'], 'LockDoor')
        self.assertEqual(args['timed_request_timeout_ms'], 1000)
        self.assertEqual(args['payload'], {})

    async def test_command_payload_preserves_unsigned_64bit_values(self):
        raw = node(**{'0/51/65529': [0]})
        mock = AsyncMock(side_effect=[[raw], {'echo': 18446744073709551615}])
        with patch.object(server, 'rpc', mock):
            response = await self.client.post('/api/command', json={
                'id': '1', 'endpoint': 0, 'cluster_id': 51, 'command_id': 0,
                'payload': {'enableKey': 'AQI=', 'eventTrigger': '18446744073709551615'}})
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual(mock.call_args_list[1].args[1]['payload']['eventTrigger'], 18446744073709551615)
        self.assertIn('18446744073709551615', (await response.json())['result_json'])

    async def test_unsupported_command_and_bad_parameters_do_not_invoke_device(self):
        raw = node(**{'0/3/65529': [0]})
        for command_id, payload in [(64, {}), (0, {}), (0, {'identifyTime': -1})]:
            mock = AsyncMock(return_value=[raw])
            with patch.object(server, 'rpc', mock):
                response = await self.client.post('/api/command', json={
                    'id': '1', 'endpoint': 0, 'cluster_id': 3, 'command_id': command_id, 'payload': payload})
            self.assertEqual(response.status, 400)
            self.assertEqual(mock.await_count, 1)

    async def test_unknown_advertised_vendor_command_can_use_exact_server_name_and_json(self):
        raw = node(**{'1/4294901761/65529': [42]})
        mock = AsyncMock(side_effect=[[raw], None])
        with patch.object(server, 'rpc', mock):
            response = await self.client.post('/api/command', json={
                'id': '1', 'endpoint': 1, 'cluster_id': 4294901761, 'command_id': 42,
                'command_name': 'VendorCommand', 'payload': {'value': 2}})
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual(mock.call_args_list[1].args[1]['command_name'], 'VendorCommand')

    async def test_manual_commands_are_not_sent_during_an_experiment(self):
        server.state['running'] = True
        with patch.object(server, 'rpc', AsyncMock()) as mock:
            response = await self.client.post('/api/command', json={})
        self.assertEqual(response.status, 409)
        mock.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
