"""Bluetooth, Zigbee, and Wi-Fi tests. They never contact Home Assistant or real devices."""
import asyncio
import contextlib
import csv
import io
import json
import socket
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import network_probes
import protocol_bluetooth as ble
import protocol_wifi as wifi
import protocol_zigbee as zigbee
from ha_client import HAClient, HAError, HATimeout, HAUnavailable
from protocol_app import coexistence, install
from protocol_core import (ACTIVE, INFRASTRUCTURE, Definition, Driver, InfrastructureError,
                           Observation, ProfileStore, ProtocolAnalyzer, ProtocolManager,
                           age_seconds, counter_delta, metric, number, public_definition,
                           request_metrics)

TOKEN = 'secret-test-token'


async def eventually(condition, timeout=5):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(.01)


class FakeHA:
    """In-memory Home Assistant client."""

    def __init__(self, **responses):
        self.responses, self.calls, self.notifications = responses, [], []
        self.subscriptions, self.connected, self.events = {}, True, {}
        self.states, self.supervisor_responses = {}, {}

    async def call(self, command, timeout=15, **data):
        self.calls.append((command, data))
        response = self.responses.get(command, HAError('Unknown command.', 'unknown_command'))
        if callable(response):
            response = response(**data)
            if asyncio.iscoroutine(response):
                response = await response
        if isinstance(response, BaseException):
            raise response
        return response

    async def notify(self, command, **data):
        self.notifications.append((command, data))

    async def subscribe(self, command, callback, timeout=15, **data):
        error = self.events.get(command)
        if isinstance(error, BaseException):
            raise error
        key = (command, data.get('topic'))
        self.subscriptions[key] = callback

        async def close():
            self.subscriptions.pop(key, None)
        return SimpleNamespace(close=close)

    async def snapshot(self, command, timeout=5, **data):
        return self.events.get(command)

    async def registries(self):
        return (self.responses.get('devices', []), self.responses.get('entities', []),
                self.responses.get('areas', {}))

    async def entity_state(self, entity_id, timeout=10):
        return self.states[entity_id]

    async def supervisor(self, path, timeout=30):
        response = self.supervisor_responses.get(path, HAError('Not available'))
        if isinstance(response, BaseException):
            raise response
        return response

    async def close(self):
        pass


class FakeDriver(Driver):
    definition = Definition(
        'fake', 'Fake', {'radio': 'Radio', 'reliability': 'Reliability', 'timing': 'Timing'},
        {**metric('last_rssi', 'RSSI', 'dBm', 'radio', '', link='last_rssi'),
         **metric('lost', 'Loss', '%', 'radio', '', stat=('loss', 'sent', 'received')),
         **metric('seen', 'Seen', '%', 'radio', '', stat=('percent', 'visible')),
         **metric('ignored', 'Ignored', '', 'radio', ''),
         **metric('external', 'External', '', 'radio', '', unavailable=(
             'requires_external_instrumentation', 'Needs a sniffer')),
         **request_metrics('fake probes')},
        ['last_rssi', 'lost', 'seen', 'requests', 'success_rate', 'p95'], {'Custom Experiment': {}})

    def __init__(self):
        self.results, self.prepared, self.released, self.resumes = [], 0, 0, 0
        self.delay, self.inflight, self.peak = 0, 0, 0

    async def discover(self, config):
        return [dict(id=name, name='Device '+name) for name in ('a', 'b')]

    async def prepare(self, devices, config):
        self.prepared += 1

    async def release(self):
        self.released += 1

    def resumed(self):
        self.resumes += 1

    async def observe(self, device, config, diagnostics):
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.inflight -= 1
        observation = Observation(
            ACTIVE, 'fake', elapsed_ms=10.0,
            values=dict(sent=4, received=3, visible=True, ignored=1), raw={'reply': 1},
            links=[dict(neighbor='link', last_rssi=-60)])
        if self.results:
            error = self.results.pop(0)
            if error:
                observation.links, observation.values = [], {}
                observation.fail(error, 5.0)
        return observation

    async def execute(self, device_id, operation, parameters, timeout, config):
        await asyncio.sleep(self.delay)
        return dict(parameters=parameters)


# --- Home Assistant client ------------------------------------------------------------------

class HAClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sockets, self.commands, self.accept = [], [], True
        app = web.Application()
        app.router.add_get('/ws', self.serve)
        self.server = TestServer(app)
        await self.server.start_server()
        self.client = HAClient(TOKEN, str(self.server.make_url('/ws')))

    async def asyncTearDown(self):
        await self.client.close()
        await self.server.close()

    async def serve(self, request):
        socket_ = web.WebSocketResponse()
        await socket_.prepare(request)
        await socket_.send_json({'type': 'auth_required'})
        login = await socket_.receive_json()
        if not self.accept or login != {'type': 'auth', 'access_token': TOKEN}:
            await socket_.send_json({'type': 'auth_invalid', 'message': TOKEN})
            return socket_
        await socket_.send_json({'type': 'auth_ok'})
        self.sockets.append(socket_)
        async for message in socket_:
            data = json.loads(message.data)
            self.commands.append(data)
            if data['type'] == 'fails':
                await socket_.send_json({'id': data['id'], 'type': 'result', 'success': False,
                                         'error': {'code': 'unknown_command', 'message': 'Unknown'}})
            elif data['type'] not in ('silent', 'zha/topology/update'):
                await socket_.send_json({'id': data['id'], 'type': 'result', 'success': True,
                                         'result': data.get('value')})
                if data['type'] == 'watch':
                    await socket_.send_json({'id': data['id'], 'type': 'event',
                                             'event': {'connection': len(self.sockets)}})
        return socket_

    async def test_concurrent_calls_are_correlated_with_increasing_ids(self):
        results = await asyncio.gather(*(self.client.call('echo', value=i) for i in range(30)))
        self.assertEqual(results, list(range(30)))
        ids = [command['id'] for command in self.commands]
        self.assertEqual(ids, sorted(set(ids)))
        self.assertEqual(len(self.sockets), 1)

    async def test_errors_timeouts_and_commands_without_results(self):
        with self.assertRaises(HAError) as raised:
            await self.client.call('fails')
        self.assertEqual(raised.exception.code, 'unknown_command')
        with self.assertRaises(HATimeout):
            await self.client.call('silent', timeout=.05)
        # ZHA never answers this command, so it must not wait or leave a pending request.
        await asyncio.wait_for(self.client.notify('zha/topology/update'), 1)
        self.assertEqual(self.client._pending, {})

    async def test_subscription_is_restored_after_a_disconnection(self):
        events = []
        subscription = await self.client.subscribe('watch', events.append)
        await eventually(lambda: events)
        pending = asyncio.create_task(self.client.call('silent'))
        await eventually(lambda: self.client._pending)
        await self.sockets[0].close()
        with self.assertRaises(HAUnavailable):
            await pending
        await eventually(lambda: len(events) == 2)
        self.assertEqual([event['connection'] for event in events], [1, 2])
        await subscription.close()
        await self.client.call('echo')
        unsubscribe = next(c for c in self.commands if c['type'] == 'unsubscribe_events')
        self.assertEqual(unsubscribe['subscription'], subscription.message_id)

    async def test_authentication_and_connection_errors_never_expose_the_token(self):
        self.accept = False
        with self.assertRaises(HAUnavailable) as raised:
            await self.client.call('echo')
        self.assertNotIn(TOKEN, str(raised.exception))
        missing = HAClient(TOKEN, 'http://127.0.0.1:1/?'+TOKEN)
        with self.assertRaises(HAUnavailable) as raised:
            await missing.call('echo')
        self.assertNotIn(TOKEN, str(raised.exception))
        await missing.close()
        with self.assertRaises(HAUnavailable):
            await HAClient('').call('echo')


# --- Shared engine --------------------------------------------------------------------------

class CoreTests(unittest.TestCase):
    def test_numbers_ages_and_counters_do_not_create_measurements(self):
        for value in ('unknown', 'unavailable', None, True, float('nan'), 'inf', [], ''):
            self.assertIsNone(number(value))
        self.assertEqual(number('-61.5'), -61.5)
        self.assertIsNone(age_seconds('2026-01-01T00:00:00'))
        self.assertGreater(age_seconds('2026-01-01T00:00:00+00:00'), 0)
        self.assertEqual(counter_delta(5, 8), 3)
        self.assertIsNone(counter_delta(8, 5))
        self.assertIsNone(counter_delta(None, 5))

    def test_every_definition_preset_and_metric_is_valid(self):
        for module in (ble, zigbee, wifi):
            definition = module.DEFINITION
            with self.subTest(definition.protocol):
                json.dumps(public_definition(definition), allow_nan=False)
                self.assertEqual(definition.validate({}), definition.default)
                for overrides in definition.presets.values():
                    self.assertTrue(definition.validate(overrides)['metrics'])
                for key, item in definition.metrics.items():
                    self.assertIn(item['group'], definition.groups, key)
                    self.assertTrue(item['explanation'], key)
                analyzer = ProtocolAnalyzer(5, 3, definition.metrics)
                json.dumps(analyzer.summary(), allow_nan=False)

    def test_invalid_settings_are_rejected(self):
        definition = FakeDriver.definition
        for invalid in ({'interval': 0}, {'interval': float('nan')}, {'interval': True}, {'count': 1.5},
                        {'record': 'yes'}, {'termination': 'never'}, {'schema_version': 2},
                        {'surprise': 1}, {'metrics': ['invented']}, {'metrics': [[]]},
                        {'device_ids': ['']}, {'device_ids': ['a\n']}, {'device_ids': 'a'},
                        {'conditions': []}, {'conditions': {'x': float('inf')}}, {'name': 'x'*201}):
            with self.subTest(invalid), self.assertRaises(ValueError):
                definition.validate(invalid)
        for module, invalid in [
                (ble, {'characteristic': 'xyz'}), (ble, {'adapter': '../hci0'}),
                (zigbee, {'z2m_topic': 'zigbee2mqtt/#'}), (zigbee, {'z2m_topic': ''}),
                (wifi, {'targets': 'http://user:pass@host'}), (wifi, {'targets': 'host:70000'}),
                (wifi, {'http_path': 'http://other/'}), (wifi, {'http_path': '/a b'})]:
            with self.subTest(invalid), self.assertRaises(ValueError):
                module.DEFINITION.validate(invalid)

    def test_profiles_persist_and_a_damaged_file_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'config_fake.json'
            store = ProfileStore(path, FakeDriver.definition)
            store.update(dict(action='save', name='Mine', config={**store.config, 'interval': 2.5}))
            store.update(dict(action='rename', name='Mine', new_name='Renamed'))
            with self.assertRaises(ValueError):
                store.update(dict(action='duplicate', name='Renamed'))
            with self.assertRaises(ValueError):
                store.update(dict(action='select', name='Missing'))
            restored = ProfileStore(str(path), FakeDriver.definition)
            self.assertEqual(restored.document['selected'], 'Renamed')
            self.assertEqual(restored.config['interval'], 2.5)
            self.assertEqual([p.name for p in Path(directory).iterdir()], ['config_fake.json'])
            path.write_text('{broken', encoding='utf-8')
            recovered = ProfileStore(path, FakeDriver.definition)
            self.assertIn('preserved', recovered.error)
            self.assertEqual(path.read_text(encoding='utf-8'), '{broken')

    def test_aggregates_ignore_warmup_and_weight_loss_by_packets(self):
        analyzer = ProtocolAnalyzer(2, 3, FakeDriver.definition.metrics)

        def row(sent, received, visible, warmup=False):
            return dict(offset_s=1, node_id='a', source='passive', warmup=warmup, ok=True,
                        elapsed_ms=None, neighbors=[], values=dict(sent=sent, received=received,
                                                                   visible=visible))
        for item in (row(100, 0, False, True), row(10, 10, True), row(1, 0, False), row(1, 1, True)):
            analyzer.add(item)
        self.assertAlmostEqual(analyzer.summary()['lost'], 100/12)
        self.assertAlmostEqual(analyzer.summary()['seen'], 200/3)
        self.assertEqual(analyzer.rolling()['lost'], 50)
        self.assertEqual(analyzer.summary()['requests'], 0)

    def test_infrastructure_errors_are_not_device_failures_or_timeouts(self):
        for error, source, timeout in [
                (HAUnavailable('timeout'), INFRASTRUCTURE, False),
                (InfrastructureError('timeout'), INFRASTRUCTURE, False),
                (TimeoutError(), ACTIVE, True), (HATimeout('No response within 1 s'), ACTIVE, True),
                (HAError('Device did not answer'), ACTIVE, False)]:
            with self.subTest(repr(error)):
                observation = Observation(ACTIVE)
                observation.fail(error, 5)
                self.assertEqual((observation.source, observation.timeout), (source, timeout))
                self.assertTrue(observation.error)


class ManagerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.driver = FakeDriver()
        self.manager = self.create(self.driver)

    async def asyncTearDown(self):
        await self.manager.stop()
        self.manager.storage.db.close()
        self.folder.cleanup()

    def create(self, driver, db=None, **options):
        return ProtocolManager(driver, db or sqlite3.connect(':memory:'),
                               Path(self.folder.name)/'config_fake.json', **options)

    @staticmethod
    def config(**options):
        return {'device_ids': ['a', 'b'], 'interval': .1, 'limit_kind': 'samples', 'count': 6, **options}

    async def run_to_end(self, **options):
        await self.manager.start(self.config(**options))
        await asyncio.wait_for(self.manager.task, 10)

    async def test_run_statistics_exports_and_history_agree(self):
        await self.run_to_end()
        manager, run = self.manager, self.manager.run
        self.assertEqual((run['state'], run['acquired_samples'], self.driver.peak), ('Completed', 6, 1))
        self.assertEqual((self.driver.prepared, self.driver.released), (1, 1))
        live = manager.summaries()
        self.assertEqual(sum(item['cumulative']['requests'] for item in live.values()), 6)
        self.assertEqual(live['a']['cumulative']['lost'], 25)
        self.assertEqual(live['a']['cumulative']['p95'], 10)
        self.assertEqual(live['a']['cumulative']['links']['link']['mean_rssi'], -60)
        row = manager.buffer[0]
        self.assertNotIn('ignored', row['values'])
        self.assertEqual(row['values']['last_rssi'], [dict(link='link', value=-60)])
        self.assertEqual(run['capabilities']['a']['external']['status'],
                         'requires_external_instrumentation')
        snapshot = manager.snapshot()
        self.assertNotIn('raw', snapshot['samples'][0])
        self.assertEqual(snapshot['latest']['a']['raw'], {'probe': 'fake', 'reply': 1})

        rows = list(csv.DictReader(io.StringIO(manager.export(run['id'], 'csv')[0].decode())))
        self.assertEqual(len(rows), 6)
        package = json.loads(manager.export(run['id'], 'json')[0])
        self.assertEqual((package['protocol'], len(package['raw_measurements'])), ('fake', 6))
        archive = zipfile.ZipFile(io.BytesIO(manager.export(run['id'], 'zip')[0]))
        self.assertIn('metric_definitions.json', archive.namelist())
        with self.assertRaises(ValueError):
            manager.export(run['id'], 'exe')

        manager.clear()
        manager.load(run['id'])
        self.assertEqual(manager.summaries()['a']['cumulative'], live['a']['cumulative'])
        manager.delete(run['id'])
        self.assertIsNone(manager.run)
        self.assertEqual(list(manager.storage.rows(run['id'])), [])

    async def test_infrastructure_failures_are_recorded_but_excluded(self):
        self.driver.results = [None, HAUnavailable('offline'), HAUnavailable('offline'),
                               RuntimeError('No reply'), None, None]
        await self.run_to_end(device_ids=['a'])
        summary = self.manager.summaries()['a']['cumulative']
        self.assertEqual((summary['requests'], summary['failed']), (4, 1))
        self.assertEqual(self.manager.run['infrastructure_failures'], 2)
        self.assertEqual(self.manager.run['acquired_samples'], 6)
        events = [e['text'] for e in self.manager.storage.events(self.manager.run['id'])
                  if e['kind'] == 'infrastructure']
        self.assertEqual(len(events), 2)

    async def test_deadline_does_not_record_an_unfinished_sample(self):
        self.driver.delay = 5
        await self.run_to_end(limit_kind='time', duration_minutes=.01)
        self.assertEqual(self.manager.run['state'], 'Completed')
        self.assertEqual(len(self.manager.buffer), 0)

    async def test_concurrency_is_limited_and_each_device_stays_sequential(self):
        self.driver.delay = .05
        await self.run_to_end(allow_concurrent=True, concurrency=8)
        self.assertEqual((self.driver.peak, len(self.manager.buffer)), (2, 6))

    async def test_pause_stops_sampling_and_is_excluded_from_timing(self):
        manager = self.manager
        await manager.start(self.config(termination='manual'))
        await eventually(lambda: len(manager.buffer) >= 2)
        manager.pause()
        await asyncio.sleep(.15)
        count, elapsed = len(manager.buffer), manager.elapsed()
        await asyncio.sleep(.5)
        self.assertEqual((len(manager.buffer), manager.elapsed()), (count, elapsed))
        manager.set_conditions({'distance_m': 5})
        manager.add_event('Moved')
        with self.assertRaises(ValueError):
            manager.delete(manager.run['id'])
        with self.assertRaises(ValueError):
            manager.add_event('  ')
        manager.resume()
        await eventually(lambda: len(manager.buffer) >= count+2)
        resumed = list(manager.buffer)[count:count+2]
        self.assertTrue(all(row['scheduling_delay_ms'] < 400 for row in resumed))
        self.assertTrue(all(row['conditions'] == {'distance_m': 5} for row in resumed))
        self.assertEqual(self.driver.resumes, 1)
        await manager.stop()
        self.assertEqual((manager.run['state'], self.driver.released), ('Stopped', 1))
        self.assertNotEqual(manager.run['initial_configuration']['conditions'],
                            manager.run['configuration']['conditions'])

    async def test_driver_errors_end_the_run_and_release_resources(self):
        with patch.object(self.driver, 'observe', AsyncMock(side_effect=KeyError('bug'))):
            await self.run_to_end()
        self.assertEqual(self.manager.run['state'], 'Error')
        self.assertEqual(self.driver.released, 1)
        with patch.object(self.driver, 'prepare', AsyncMock(side_effect=ValueError('not possible'))):
            with self.assertRaisesRegex(ValueError, 'not possible'):
                await self.manager.start(self.config())
        self.assertEqual((self.driver.released, self.manager.active), (2, False))
        for invalid in (self.config(device_ids=[]), self.config(device_ids=['missing'])):
            with self.assertRaises(ValueError):
                await self.manager.start(invalid)

    async def test_immediate_stop_still_finishes_and_releases_the_run(self):
        await self.manager.start(self.config(auto_resume=True))
        await self.manager.stop()
        run = self.manager.storage.run(self.manager.run['id'])
        self.assertEqual((run['state'], self.driver.released), ('Stopped', 1))
        self.assertTrue(run['finished_at'])
        self.assertFalse(self.manager.storage.last_checkpoint()['active'])

    async def test_warmup_is_recorded_but_excluded(self):
        await self.run_to_end(warmup_seconds=3600)
        self.assertEqual(self.manager.summaries()['a']['cumulative']['requests'], 0)
        self.assertEqual(len(list(self.manager.storage.rows(self.manager.run['id']))), 6)

    async def test_manual_operations_and_experiments_exclude_each_other(self):
        self.driver.delay = .1
        operation = asyncio.create_task(self.manager.execute_operation(
            dict(id='a', operation='x', parameters={'value': 1})))
        await eventually(lambda: self.manager.operation_lock.locked())
        self.assertEqual(self.manager.operation_device, 'a')
        with self.assertRaisesRegex(ValueError, 'manual operation'):
            await self.manager.start(self.config())
        with self.assertRaisesRegex(ValueError, 'already in progress'):
            await self.manager.execute_operation(dict(id='a', operation='x'))
        self.assertEqual((await operation)['result'], {'parameters': {'value': 1}})
        self.assertIsNone(self.manager.operation_device)
        for invalid in ({'timeout': 0}, {'timeout': 'x'}, {'parameters': [1]}):
            with self.assertRaises(ValueError):
                await self.manager.execute_operation(dict(id='a', operation='x', **invalid))
        await self.manager.start(self.config(termination='manual'))
        with self.assertRaisesRegex(ValueError, 'Stop the experiment'):
            await self.manager.execute_operation(dict(id='a', operation='x'))

    async def test_overlapping_protocols_are_recorded(self):
        other = self.create(FakeDriver())
        for manager in (self.manager, other):
            manager.siblings = [self.manager, other]
        await self.manager.start(self.config(termination='manual'))
        run = await other.start(self.config(termination='manual'))
        self.assertEqual(run['concurrent_protocols'], ['fake'])
        await other.stop()
        texts = [event['text'] for event in self.manager.storage.events(self.manager.run['id'])
                 if event['kind'] == 'concurrency']
        self.assertEqual(texts, ['Fake experiment started', 'Fake experiment ended'])
        other.storage.db.close()

    async def test_restart_recovers_data_and_resumes_only_when_enabled(self):
        path = Path(self.folder.name)/'fake.sqlite'
        for auto_resume in (False, True):
            with self.subTest(auto_resume=auto_resume):
                first = self.create(FakeDriver(), sqlite3.connect(path))
                config = self.config(termination='manual', auto_resume=auto_resume)
                first.config.update(dict(action='save', config=config))
                await first.start(config)
                await eventually(lambda: first.run['recorded_samples'] >= 2)
                previous, samples = first.run['id'], first.run['recorded_samples']
                await first.shutdown(None)
                first.storage.db.close()
                second = self.create(FakeDriver(), sqlite3.connect(path))
                await second.startup(None)
                if auto_resume:
                    await eventually(lambda: second.active)
                    self.assertEqual(second.run['resumed_from'], previous)
                else:
                    await asyncio.sleep(.1)
                    self.assertIsNone(second.run)
                self.assertGreaterEqual(len(list(second.storage.rows(previous))), samples)
                await second.stop()
                second.storage.db.close()


# --- Bluetooth ------------------------------------------------------------------------------

ADDRESS = 'AA:BB:CC:DD:EE:01'


def advertisement(seconds=0, rssi=-70, source='S1', address=ADDRESS, **extra):
    return dict(address=address, name='Beacon', rssi=rssi, tx_power=extra.pop('tx_power', None),
                source=source, connectable=True, service_uuids=[], manufacturer_data={'76': '00'},
                service_data={}, time=time.time()+seconds, raw=None, **extra)


class BluetoothTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ha = FakeHA(devices=[dict(id='dev1', name='Beacon', name_by_user='Desk tag',
                                       area_id='lab', connections=[['bluetooth', ADDRESS.lower()]])],
                         areas={'lab': 'Laboratory'})
        self.driver = ble.BluetoothDriver(self.ha)

    async def asyncTearDown(self):
        await self.driver.close()

    def config(self, **options):
        return ble.DEFINITION.validate({'device_ids': [ADDRESS], **options})

    async def start(self, **options):
        config = self.config(**options)
        await self.driver.prepare([{'id': ADDRESS}], config)
        return config

    def send(self, **event):
        self.ha.subscriptions[('bluetooth/subscribe_advertisements', None)](event)

    async def test_history_is_inventory_and_only_new_reports_are_measurements(self):
        config = await self.start()
        self.ha.subscriptions[('bluetooth/subscribe_scanner_details', None)](
            {'add': [dict(source='S1', name='Hall proxy', adapter='S1', connectable=True,
                          scanner_type='remote')]})
        self.send(add=[advertisement(-30, -40)])
        row = await self.driver.observe({'id': ADDRESS}, config, True)
        self.assertEqual((row.source, row.links, row.values['reports']), ('passive', [], 0))
        self.assertEqual(row.freshness, 'no_new_report')
        self.assertGreater(row.values['last_seen_age'], 25)

        report = advertisement(.1, -60, tx_power=4)
        self.send(add=[report, report, advertisement(.2, -70, tx_power=4)])
        self.send(add=[advertisement(.3, -127, 'S2')])
        row = await self.driver.observe({'id': ADDRESS}, config, True)
        links = {link['source_id']: link for link in row.links}
        self.assertEqual(row.values['reports'], 3)
        self.assertEqual(row.values['scanner_switches'], 1)
        self.assertEqual(links['S1']['neighbor'], 'Hall proxy')
        self.assertEqual((links['S1']['last_rssi'], links['S1']['average_rssi']), (-70, -65))
        self.assertIsNone(links['S2']['last_rssi'])
        self.assertNotIn('path_loss', row.values)
        self.assertNotIn('report_rate', row.values)
        self.assertEqual((await self.driver.observe({'id': ADDRESS}, config, True)).links, [])

    async def test_presence_follows_home_assistant_and_disconnection_is_infrastructure(self):
        config = await self.start()
        self.send(add=[advertisement(.1)])
        self.assertTrue((await self.driver.observe({'id': ADDRESS}, config, True)).values['present'])
        self.send(remove=[{'address': ADDRESS}])
        self.assertFalse((await self.driver.observe({'id': ADDRESS}, config, True)).values['present'])
        self.ha.connected = False
        row = await self.driver.observe({'id': ADDRESS}, config, True)
        self.assertEqual((row.source, row.ok, row.values), (INFRASTRUCTURE, False, {}))

    async def test_rates_require_bluez_and_external_metrics_stay_unavailable(self):
        report = self.driver.report({'id': ADDRESS}, self.config())
        self.assertEqual(report['last_rssi']['status'], 'supported')
        self.assertEqual(report['report_rate']['status'], 'unsupported')
        self.assertIn('suppresses', report['report_rate']['reason'])
        self.assertEqual(report['adv_pdr']['status'], 'requires_external_instrumentation')
        with patch.object(ble.BlueZ, 'status', return_value=('requires_additional_permissions', 'D-Bus')):
            report = self.driver.report({'id': ADDRESS}, self.config(gatt_mode='connect'))
            self.assertEqual(report['gatt_connect']['status'], 'requires_additional_permissions')
            for options in ({'passive_source': 'bluez'}, {'gatt_mode': 'connect'}):
                with self.assertRaisesRegex(ValueError, 'D-Bus'):
                    await self.start(**options)
        for options in ({'passive_source': 'none'}, {'gatt_mode': 'read'}, {'transport': 'bredr'}):
            with self.assertRaises(ValueError):
                await self.start(**options)

    async def test_bluez_reports_lower_bound_rate_and_requests_duplicates(self):
        scanner = MagicMock(start=AsyncMock(), stop=AsyncMock())
        with patch.object(ble.BlueZ, 'status', return_value=('supported', '')), \
                patch('bleak.BleakScanner', return_value=scanner) as create:
            config = await self.start(passive_source='bluez', adapter='hci1', transport='auto')
            self.assertEqual(create.call_args.kwargs['bluez'], {
                'adapter': 'hci1', 'filters': {'Transport': 'auto', 'DuplicateData': True}})
            device = SimpleNamespace(address=ADDRESS.lower(), name='Beacon')
            packet = SimpleNamespace(local_name=None, rssi=-50, tx_power=None, service_uuids=[],
                                     manufacturer_data={})
            for _ in range(3):
                self.driver.bluez.on_detection(device, packet)
                await asyncio.sleep(.03)
            row = await self.driver.observe({'id': ADDRESS}, config, True)
            self.assertGreater(row.values['report_rate'], 0)
            self.assertGreater(row.values['report_interval'], 10)
            self.assertTrue(row.values['present'])
            await self.driver.release()
            scanner.stop.assert_awaited_once()

    async def test_discovery_uses_registry_names_and_keeps_selected_devices(self):
        missing = 'AA:BB:CC:DD:EE:99'
        config = self.config(device_ids=[missing])
        await self.driver.monitor.ensure()
        self.send(add=[advertisement(.1), advertisement(.1, -40, address='11:22:33:44:55:66')])
        devices = await self.driver.discover(config)
        self.assertEqual((devices[0]['name'], devices[0]['area']), ('Desk tag', 'Laboratory'))
        self.assertIn(missing, [device['id'] for device in devices])

    async def test_inventory_is_bounded_without_removing_selected_devices(self):
        store = ble.ReportStore()
        store.track([ADDRESS])
        store.record(dict(address=ADDRESS, time=1, rssi=-1, tx_power=None, source='S'))
        for i in range(ble.MAX_INVENTORY+50):
            store.record(dict(address=str(i), time=2+i, rssi=-1, tx_power=None, source='S'))
        self.assertEqual(len(store.devices), ble.MAX_INVENTORY)
        self.assertIn(ADDRESS, store.devices)

    def gatt(self, **options):
        characteristic = SimpleNamespace(
            uuid=ble.normalize_uuid('2a00'), handle=3, description='Device Name', properties=['read'],
            max_write_without_response_size=244)
        services = MagicMock()
        services.__iter__.side_effect = lambda: iter([SimpleNamespace(
            uuid='1800', description='Generic Access', characteristics=[characteristic])])
        services.get_characteristic.side_effect = \
            lambda key: characteristic if key in (3, characteristic.uuid) else None
        client = MagicMock(services=services, is_connected=True, connect=AsyncMock(),
                           disconnect=AsyncMock(), write_gatt_char=AsyncMock(),
                           read_gatt_char=AsyncMock(return_value=bytearray(b'Tag')))
        for name, value in options.items():
            setattr(client, name, value)
        return client

    @contextlib.contextmanager
    def bluez(self, client, found=True):
        with patch.object(ble.BlueZ, 'status', return_value=('supported', '')), \
                patch.object(ble.BlueZ, 'find', AsyncMock(
                    return_value=(SimpleNamespace(address=ADDRESS) if found else None, 12.0))), \
                patch('bleak.BleakClient', return_value=client) as create:
            yield create

    async def test_gatt_connection_test_excludes_scan_time_and_always_disconnects(self):
        client = self.gatt()
        with self.bluez(client):
            config = await self.start(gatt_mode='connect', characteristic='2a00')
            row = await self.driver.observe({'id': ADDRESS}, config, True)
            self.assertEqual((row.source, row.probe, row.ok), (ACTIVE, 'gatt_connect', True))
            self.assertEqual(row.elapsed_ms, row.values['gatt_connect'])
            self.assertEqual((row.values['gatt_scan'], row.values['gatt_mtu']), (12.0, 247))
            self.assertIn('gatt_read', row.values)
            client.read_gatt_char.assert_awaited_with(config['characteristic'], use_cached=False)
            client.disconnect.assert_awaited_once()
            client.read_gatt_char.side_effect = RuntimeError('Read not permitted')
            row = await self.driver.observe({'id': ADDRESS}, config, True)
            self.assertEqual((row.ok, row.error), (False, 'Read not permitted'))
            self.assertEqual(client.disconnect.await_count, 2)

    async def test_gatt_read_reuses_the_connection_and_counts_unexpected_disconnections(self):
        client = self.gatt()
        with self.bluez(client) as create:
            config = await self.start(gatt_mode='read', characteristic='2a00')
            first = await self.driver.observe({'id': ADDRESS}, config, True)
            second = await self.driver.observe({'id': ADDRESS}, config, True)
            self.assertEqual(create.call_count, 1)
            self.assertIn('gatt_connect', first.values)
            self.assertNotIn('gatt_connect', second.values)
            self.assertEqual(second.elapsed_ms, second.values['gatt_read'])
            create.call_args.kwargs['disconnected_callback'](client)
            client.is_connected = False
            third = await self.driver.observe({'id': ADDRESS}, config, True)
            self.assertEqual((create.call_count, third.values['gatt_drops']), (2, 1))
            await self.driver.release()
            client.disconnect.assert_awaited_once()

    async def test_adapter_errors_are_separate_from_missing_devices(self):
        failing = self.gatt(connect=AsyncMock(side_effect=RuntimeError('org.bluez.Error.InProgress')))
        with self.bluez(failing):
            config = await self.start(gatt_mode='connect')
            row = await self.driver.observe({'id': ADDRESS}, config, True)
            self.assertEqual(row.source, INFRASTRUCTURE)
        with self.bluez(self.gatt(), found=False):
            row = await self.driver.observe({'id': ADDRESS}, config, True)
            self.assertEqual((row.source, row.ok, row.timeout), (ACTIVE, False, True))

    async def test_gatt_operations_validate_input_before_connecting(self):
        client, config = self.gatt(), self.config()
        with self.bluez(client) as create:
            for operation, parameters in [
                    ('write', {'characteristic': '2a00', 'value': 'xyz'}), ('write', {'value': ''}),
                    ('notify', {'seconds': 0}), ('unpair', {})]:
                with self.assertRaises(ValueError):
                    await self.driver.execute(ADDRESS, operation, parameters, 5, config)
            create.assert_not_called()
            await self.driver.catalog(ADDRESS, True, config)
            catalog = await self.driver.catalog(ADDRESS, False, config)
            read = next(o for o in catalog['operations'] if o['id'] == 'read')
            self.assertEqual(read['fields'][0]['options'][0][0], 'handle:3')
            result = await self.driver.execute(
                ADDRESS, 'read', {'characteristic': 'handle:3'}, 5, config)
            self.assertEqual((result['hex'], result['text']), ('546167', 'Tag'))
            await self.driver.execute(ADDRESS, 'write', {
                'characteristic': '2a00', 'value': '0x01 FF', 'response': False}, 5, config)
            self.assertEqual(client.write_gatt_char.await_args.args[1], b'\x01\xff')
            self.assertFalse(client.write_gatt_char.await_args.kwargs['response'])
            with self.assertRaisesRegex(ValueError, 'does not expose'):
                await self.driver.execute(ADDRESS, 'read', {'characteristic': '2a01'}, 5, config)
            self.assertEqual(client.disconnect.await_count, create.call_count)


# --- Zigbee ---------------------------------------------------------------------------------

IEEE = '00:11:22:33:44:55:66:77'
Z2M_IEEE = '0x0011223344556677'


def zha_device(**options):
    return {**dict(ieee=IEEE, nwk=0x1234, name='Sensor', user_given_name='Window', area_id='lab',
                   manufacturer='Maker', model='M1', power_source='Mains', lqi=180, rssi=-61,
                   last_seen='2026-11-30T21:00:00', available=True, device_type='EndDevice',
                   active_coordinator=False, neighbors=[], routes=[], device_reg_id='d1'), **options}


def zcl_response(*frame, lqi=142):
    """Shape of ZclPayload after Zigbee2MQTT converts its Node.js Buffer to JSON."""
    return dict(clusterID=0, address=4660, endpoint=1, linkquality=lqi, groupID=0, wasBroadcast=False,
                destinationEndpoint=1, data=dict(type='Buffer', data=list(frame)))


READ_OK = (0x18, 7, 0x01, 0, 0, 0, 0x20, 8)


class ZigbeeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ha = FakeHA(areas={'lab': 'Laboratory'})
        self.driver = zigbee.ZigbeeDriver(self.ha)

    async def asyncTearDown(self):
        await self.driver.close()

    def config(self, **options):
        return zigbee.DEFINITION.validate(options)

    def use_zha(self, info=None):
        self.info = info or zha_device()
        self.ha.events['mqtt/subscribe'] = HAError('Unknown command.', 'unknown_command')
        self.ha.responses.update({
            'zha/devices': lambda: [zha_device(ieee='c', active_coordinator=True), self.info],
            'zha/device': lambda ieee: self.info,
            'zha/devices/clusters': [dict(id=0, type='in', name='Basic', endpoint_id=2),
                                     dict(id=6, type='in', name='OnOff', endpoint_id=2)],
            'zha/devices/clusters/attributes': lambda cluster_id, **_: [dict(id=cluster_id, name='attr')],
            'zha/devices/clusters/commands': lambda cluster_id, **_:
                [dict(id=1, type='server', name='on')] if cluster_id == 6 else [],
            'zha/devices/clusters/attributes/value': '8', 'call_service': {}})

    def mqtt(self, topic, payload, retain=False, subscription=None):
        callback = self.ha.subscriptions[('mqtt/subscribe', subscription or topic)]
        callback(dict(topic=topic, payload=payload if isinstance(payload, str) else json.dumps(payload),
                      retain=retain))

    async def use_z2m(self, version='2.7.0', reply=None):
        self.published = []

        def publish(domain, service, service_data):
            self.published.append(service_data)
            data = json.loads(service_data['payload'])
            if reply is not None and '/bridge/request/' in service_data['topic']:
                topic = service_data['topic'].replace('/request/', '/response/')
                self.mqtt(topic, {**reply, 'transaction': data['transaction']},
                          subscription='zigbee2mqtt/bridge/response/#')
            return {}
        self.ha.responses['call_service'] = publish
        starting = asyncio.create_task(self.driver.z2m.ensure('zigbee2mqtt'))
        await eventually(lambda: ('mqtt/subscribe', 'zigbee2mqtt/bridge/response/#') in self.ha.subscriptions)
        self.mqtt('zigbee2mqtt/bridge/state', {'state': 'online'})
        self.mqtt('zigbee2mqtt/bridge/info', dict(
            version=version, network=dict(channel=15, pan_id=6754, extended_pan_id='0xdd'),
            coordinator=dict(ieee_address='0x00', type='EmberZNet', meta={}),
            config=dict(mqtt=dict(password='mqtt-secret'), advanced=dict(network_key=[1, 2, 3]))))
        self.mqtt('zigbee2mqtt/bridge/devices', [
            dict(ieee_address='0x00', type='Coordinator', friendly_name='Coordinator'),
            dict(ieee_address=Z2M_IEEE, type='Router', friendly_name='hall/lamp', network_address=0x1234,
                 power_source='Mains (single phase)', disabled=False,
                 endpoints={'11': dict(clusters=dict(input=['genBasic', 'genOnOff'], output=[]))},
                 definition=dict(vendor='Maker', model='L1', exposes=[
                     dict(type='light', features=[dict(property='state')])]))])
        self.assertTrue(await starting)

    async def z2m_device(self, config):
        return next(d for d in await self.driver.discover(config) if d['backend'] == 'z2m')

    async def test_zha_probe_reads_the_device_and_only_new_frames_update_links(self):
        self.use_zha()
        config = self.config()
        device = (await self.driver.discover(config))[0]
        self.assertEqual((device['id'], device['name'], device['area']), ('zha:'+IEEE, 'Window', 'Laboratory'))
        await self.driver.prepare([device], config)
        first = await self.driver.observe(device, config, True)
        read = next(d for c, d in self.ha.calls if c == 'zha/devices/clusters/attributes/value')
        self.assertEqual((read['endpoint_id'], read['cluster_id'], read['attribute']), (2, 0, 0))
        self.assertEqual((first.ok, first.source, first.freshness), (True, ACTIVE, 'cached'))
        self.assertEqual(first.links, [dict(neighbor=zigbee.LAST_HOP, last_rssi=-61, lqi=180)])
        self.assertNotIn('new_frame', first.values)
        second = await self.driver.observe(device, config, True)
        self.assertEqual((second.links, second.values['new_frame'], second.values['address_changed']),
                         ([], False, False))
        self.info = zha_device(last_seen='2026-11-30T21:00:05', nwk=0x9999, lqi=90)
        third = await self.driver.observe(device, config, True)
        self.assertEqual((third.links[0]['lqi'], third.values['new_frame']), (90, True))
        self.assertTrue(third.values['address_changed'])
        self.assertEqual(third.values['network_address'], '0x9999')
        self.assertEqual((await self.driver.observe(device, config, False)).links, [])

    async def test_zha_failures_are_distinguished_from_home_assistant_failures(self):
        self.use_zha()
        config = self.config(passive=False)
        device = (await self.driver.discover(config))[0]
        await self.driver.prepare([device], config)
        for response, source, timeout in [
                ('None', ACTIVE, False), (HAError('Failed to deliver message'), ACTIVE, False),
                (HATimeout('No response within 1 s'), ACTIVE, True),
                (HAUnavailable('closed'), INFRASTRUCTURE, False)]:
            self.ha.responses['zha/devices/clusters/attributes/value'] = response
            row = await self.driver.observe(device, config, True)
            with self.subTest(repr(response)):
                self.assertEqual((row.ok, row.source, row.timeout), (False, source, timeout))

    async def test_network_keys_and_mqtt_passwords_are_never_kept(self):
        self.use_zha()
        self.ha.responses['zha/network/settings'] = dict(
            radio_type='ezsp', device=dict(path='/dev/ttyUSB0'), settings=dict(
                network_info=dict(channel=20, pan_id='1A62', network_key=dict(key='NETKEY'),
                                  tc_link_key=dict(key='LINKKEY'), key_table=[dict(key='DEVKEY')],
                                  stack_specific=dict(ezsp=dict(hashed_tclk='HASHKEY'))),
                node_info=dict(ieee='c', model='ZBT-2')))
        sections = await self.driver.environment(self.config())
        text = json.dumps(sections)+repr(self.driver.zha_network)
        self.assertIn('ZBT-2', text)
        for secret in ('NETKEY', 'LINKKEY', 'DEVKEY', 'HASHKEY', 'ttyUSB0'):
            self.assertNotIn(secret, text)
        self.ha.events.clear()
        await self.use_z2m()
        text = json.dumps(await self.driver.environment(self.config()))+repr(vars(self.driver.z2m))
        self.assertIn('EmberZNet', text)
        for secret in ('mqtt-secret', 'network_key'):
            self.assertNotIn(secret, text)

    async def test_z2m_probe_is_correlated_read_only_and_reports_response_lqi(self):
        await self.use_z2m(reply=dict(status='ok', data=zcl_response(*READ_OK)))
        config = self.config(timeout=5)
        device = await self.z2m_device(config)
        self.assertEqual((device['name'], device['basic_endpoint']), ('hall/lamp', 11))
        await self.driver.prepare([device], config)
        row = await self.driver.observe(device, config, True)
        self.assertTrue(row.ok, row.error)
        self.assertEqual(row.raw['read_result']['value'], 8)
        self.assertEqual((row.links[0]['lqi'], row.freshness), (142, 'fresh'))
        self.assertEqual([item['topic'] for item in self.published], ['zigbee2mqtt/bridge/request/action'])
        request = json.loads(self.published[0]['payload'])
        self.assertEqual((request['action'], self.published[0]['retain']), ('raw', False))
        parameters = request['params']
        self.assertEqual((parameters['ieee_address'], parameters['network_address'],
                          parameters['dst_endpoint'], parameters['timeout']), (Z2M_IEEE, 0x1234, 11, 5000))
        self.assertEqual(parameters['zcl']['command_key'], 'read')
        self.assertEqual(self.driver.z2m.pending, {})

    async def test_z2m_device_errors_and_silence_have_different_meanings(self):
        await self.use_z2m(reply=dict(status='error', error='ZCL read failed (Timeout - 4660)'))
        config = self.config(passive=False)
        device = await self.z2m_device(config)
        row = await self.driver.observe(device, config, True)
        self.assertEqual((row.source, row.timeout), (ACTIVE, True))
        with patch.object(self.driver.z2m, 'publish', AsyncMock()):
            with self.assertRaises(InfrastructureError):
                await self.driver.z2m.request('action', {}, .05)
        self.mqtt('zigbee2mqtt/bridge/state', 'offline')
        row = await self.driver.observe(device, config, True)
        self.assertEqual((row.source, row.timeout), (INFRASTRUCTURE, False))

    async def test_old_z2m_versions_can_only_be_monitored_passively(self):
        for version in ('2.6.4', '1.42.0', 'dev', None):
            await self.use_z2m(version)
            config = self.config()
            device = await self.z2m_device(config)
            with self.subTest(version), self.assertRaisesRegex(ValueError, '2.7.0'):
                await self.driver.prepare([device], config)
            self.assertEqual(self.driver.report(device, config)['requests']['status'], 'unsupported')
            self.assertNotIn('read', [o['id'] for o in self.driver.z2m_catalog(device)['operations']])
            await self.driver.prepare([device], self.config(active_probe=False))

    async def test_z2m_passive_messages_ignore_retained_state(self):
        await self.use_z2m()
        config = self.config(active_probe=False)
        device = await self.z2m_device(config)
        await self.driver.prepare([device], config)
        topic = 'zigbee2mqtt/hall/lamp'
        self.mqtt(topic, dict(linkquality=10), retain=True)
        self.mqtt(topic, dict(linkquality=99))
        self.mqtt(topic+'/availability', {'state': 'online'}, retain=True)
        self.mqtt('zigbee2mqtt/bridge/health', dict(devices={Z2M_IEEE: dict(
            messages=12, messages_per_sec=.5, leave_count=1, network_address_changes=2)}))
        row = await self.driver.observe(device, config, False)
        self.assertEqual((row.values['messages'], row.links[0]['lqi']), (1, 99))
        self.assertTrue(row.values['controller_available'])
        self.assertEqual((row.values['leave_count'], row.values['address_changes']), (1, 2))
        row = await self.driver.observe(device, config, False)
        self.assertEqual((row.values['messages'], row.links, row.freshness), (0, [], 'no_new_report'))
        self.ha.connected = False
        self.assertEqual((await self.driver.observe(device, config, False)).source, INFRASTRUCTURE)
        await self.driver.release()
        self.assertNotIn(('mqtt/subscribe', topic), self.ha.subscriptions)

    async def test_parent_is_set_only_by_an_explicit_relationship(self):
        values = {}
        neighbors = [dict(ieee='r1', relationship='Sibling', lqi=255, depth=1)]
        self.driver.topology_values('dev', values, neighbors, [])
        self.assertNotIn('parent', values)
        self.driver.topology_values('dev', values, neighbors, [
            dict(device='r2', neighbor='dev', relationship='Child', lqi=1, depth=1)])
        self.assertEqual(values['parent'], 'r2')

    async def test_topology_scans(self):
        self.use_zha()
        result = await asyncio.wait_for(
            self.driver.execute('', 'scan_zha', {}, 5, self.config()), 1)
        self.assertTrue(result['started'])
        self.assertEqual(self.ha.notifications, [('zha/topology/update', {})])
        self.ha.events.clear()
        await self.use_z2m(reply=dict(status='ok', data=dict(type='raw', value=dict(
            nodes=[dict(ieeeAddr=Z2M_IEEE, friendlyName='hall/lamp', failed=['lqi'])],
            links=[dict(source=dict(ieeeAddr='0xchild'), target=dict(ieeeAddr=Z2M_IEEE),
                        relationship=1, lqi=77, depth=2)]))))
        result = await self.driver.execute('', 'scan_z2m', {'routes': False}, 5, self.config())
        self.assertEqual((result['links'], result['incomplete'][0]['failed']), (1, ['lqi']))
        self.assertEqual(self.driver.z2m_edges()[0]['relationship'], 'Child')

    async def test_operations_accept_only_targets_from_the_device_catalog(self):
        self.use_zha()
        config, device_id = self.config(), 'zha:'+IEEE
        for operation, parameters in [
                ('read', {'cluster': '2/6/in', 'attribute': '0'}),
                ('read', {'cluster': '1/6/in', 'attribute': '6'}),
                ('command', {'cluster': '2/0/in', 'command': 'server:1', 'params': {}}),
                ('command', {'cluster': '2/6/in', 'command': 'server:1', 'params': []}),
                ('remove', {})]:
            with self.subTest(operation=operation, parameters=parameters), self.assertRaises(ValueError):
                await self.driver.execute(device_id, operation, parameters, 5, config)
        self.assertNotIn('call_service', [command for command, _ in self.ha.calls])
        result = await self.driver.execute(
            device_id, 'read', {'cluster': '2/6/in', 'attribute': '6'}, 5, config)
        self.assertEqual(result['value'], '8')
        await self.driver.execute(device_id, 'command', {
            'cluster': '2/6/in', 'command': 'server:1', 'params': {}}, 5, config)
        service = self.ha.calls[-1][1]
        self.assertEqual((service['domain'], service['service']), ('zha', 'issue_zigbee_cluster_command'))
        self.assertEqual(service['service_data']['command'], 1)
        with self.assertRaises(ValueError):
            await self.driver.execute('zha:other', 'read', {}, 5, config)

    async def test_z2m_set_is_published_once_without_claiming_success(self):
        await self.use_z2m()
        result = await self.driver.execute(
            'z2m:'+Z2M_IEEE, 'set', {'payload': {'state': 'ON'}}, 5, self.config())
        self.assertEqual([p['topic'] for p in self.published], ['zigbee2mqtt/hall/lamp/set'])
        self.assertIn('not confirmed', result['note'])
        with self.assertRaises(ValueError):
            await self.driver.execute('z2m:'+Z2M_IEEE, 'set', {'payload': {}}, 5, self.config())

    async def test_missing_integrations_are_reported(self):
        self.ha.events['mqtt/subscribe'] = HAError('Unknown command.', 'unknown_command')
        self.assertEqual(await self.driver.discover(self.config()), [])
        self.assertIn('ZHA is not set up', self.driver.backends['zha'][1])
        self.assertIn('MQTT integration is not set up', self.driver.backends['z2m'][1])

    def test_zcl_responses(self):
        self.assertEqual(zigbee.decode_read_response(
            zcl_response(0x1C, 0x5F, 0x11, 7, 1, 5, 0, 0, 0x29, 0x18, 0xFC))['value'], -1000)
        for response in (zcl_response(0x18, 7, 1, 0, 0, 0x86), zcl_response(0x18, 7, 0x0B, 0, 0x81),
                         zcl_response(), zcl_response(0x18), {}, None, dict(data='text')):
            with self.subTest(response), self.assertRaises(HAError):
                zigbee.decode_read_response(response)
        self.assertEqual(zigbee.decode_value(0x42, b'\x02hi'), 'hi')
        self.assertIsNone(zigbee.decode_value(0x48, b'\x00'))
        self.assertIsNone(zigbee.decode_value(0x20, b'\x00\x01'))


# --- Wi-Fi ----------------------------------------------------------------------------------

def wifi_node(node_id=5, **attributes):
    return dict(node_id=node_id, attributes={
        '0/54/0': 'qrvM3e7/', '0/54/1': 4, '0/54/2': 5, '0/54/3': 6, '0/54/4': -58, '0/54/5': 10,
        '0/54/6': 100, '0/54/11': 72200000, '0/40/2': 1, **attributes})


class WiFiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.node = wifi_node()
        self.ha = FakeHA(
            devices=[
                dict(id='plug', name='Plug', connections=[['mac', 'aa:bb:cc:00:00:01']],
                     identifiers=[['shelly', 'x']], configuration_url='http://192.0.2.9/'),
                dict(id='esp', name='ESP', connections=[['mac', 'aa:bb:cc:00:00:02']],
                     identifiers=[['esphome', 'x']], configuration_url='homeassistant://config'),
                dict(id='bulb', name='Bulb', connections=[['mac', 'aa:bb:cc:00:00:03']],
                     identifiers=[['matter', 'x']]),
                dict(id='tag', name='Tag', connections=[['bluetooth', 'AA:BB:CC:00:00:04']]),
                dict(id='sensor', name='Zigbee', connections=[['zigbee', '00:11']])],
            entities=[
                dict(entity_id='sensor.esp_wifi_signal', device_id='esp'),
                dict(entity_id='sensor.esp_percent', device_id='esp',
                     original_device_class='signal_strength'),
                dict(entity_id='sensor.esp_rssi_disabled', device_id='esp', disabled_by='user'),
                dict(entity_id='sensor.tag_rssi', device_id='tag')])
        self.ha.events['dhcp/subscribe_discovery'] = {'add': [
            dict(mac_address='AA:BB:CC:00:00:03', hostname='bulb', ip_address='192.0.2.3')]}
        self.rpc_calls = []

        async def rpc(command, args=None, timeout=15, **_):
            self.rpc_calls.append((command, args))
            if command == 'get_nodes':
                return [self.node]
            return {path: self.node['attributes'].get(path) for path in args['attribute_path']}

        async def matter_devices():
            return [dict(id='5', name='Bulb', area=None, manufacturer='Maker', product_name='B1',
                         ha_device_id='bulb', available=True)]
        self.driver = wifi.WiFiDriver(self.ha, rpc, matter_devices)

    def config(self, **options):
        return wifi.DEFINITION.validate({'timeout': 2, **options})

    async def devices(self, **options):
        return {d['id']: d for d in await self.driver.discover(self.config(**options))}

    async def test_discovery_merges_sources_and_excludes_other_radios(self):
        devices = await self.devices(targets='Gateway = 192.0.2.1\nnas.local:8080')
        self.assertEqual(set(devices), {'matter:5', 'ha:plug', 'ha:esp', 'host:192.0.2.1',
                                        'host:nas.local:8080'})
        self.assertEqual(devices['matter:5']['host'], '192.0.2.3')
        self.assertEqual((devices['ha:plug']['host'], devices['ha:plug']['vendor']), ('192.0.2.9', 'shelly'))
        self.assertIn('not confirmed', devices['ha:plug']['evidence'])
        self.assertIsNone(devices['ha:esp']['host'])
        self.assertEqual(devices['ha:esp']['signal_entities'],
                         ['sensor.esp_percent', 'sensor.esp_wifi_signal'])
        self.assertEqual(devices['host:nas.local:8080']['port'], 8080)

    async def test_preparation_explains_impossible_configurations(self):
        devices = await self.devices()
        for device, options in [
                ('ha:esp', {'probe': 'icmp'}), ('ha:esp', {}), ('ha:plug', {'probe': 'matter'}),
                ('ha:plug', {'probe': 'none'}), ('matter:5', {'ping_count': 100})]:
            with self.subTest(device=device, options=options), self.assertRaises(ValueError), \
                    patch.object(network_probes, 'open_ping_socket', return_value=(MagicMock(), False)):
                await self.driver.prepare([devices[device]], self.config(**options))
        with patch.object(network_probes, 'open_ping_socket',
                          side_effect=network_probes.PingPermissionError('not allowed')):
            with self.assertRaisesRegex(ValueError, 'not allowed'):
                await self.driver.prepare([devices['matter:5']], self.config())

    async def test_icmp_burst_values_and_total_loss(self):
        device = (await self.devices())['ha:plug']
        config = self.config(probe='icmp', ping_count=4)
        result = dict(sent=4, received=3, loss=25.0, mean_ms=2.0, min_ms=1.0, max_ms=3.0,
                      jitter_ms=1.0, ttl=64, replies=[], address='192.0.2.9', dns_ms=.1)
        with patch.object(network_probes, 'ping', AsyncMock(return_value=result)):
            row = await self.driver.observe(device, config, False)
            self.assertEqual((row.ok, row.elapsed_ms, row.values['burst_loss']), (True, 2.0, 25.0))
            self.assertNotIn('dns_time', row.values)
            result.update(received=0, mean_ms=None, loss=100.0)
            row = await self.driver.observe(device, config, False)
        self.assertEqual((row.ok, row.timeout, row.values['burst_sent']), (False, True, 4))
        with patch.object(network_probes, 'ping',
                          AsyncMock(side_effect=network_probes.PingPermissionError('x'))):
            row = await self.driver.observe(device, config, False)
        self.assertEqual(row.source, INFRASTRUCTURE)

    async def test_matter_values_counters_and_infrastructure(self):
        device = (await self.devices())['matter:5']
        config = self.config(probe='matter')
        row = await self.driver.observe(device, config, True)
        self.assertTrue(row.ok, row.error)
        self.assertEqual(row.links[0]['last_rssi'], -58)
        self.assertEqual(row.values['bssid'], 'AA:BB:CC:DD:EE:FF')
        self.assertEqual((row.values['security'], row.values['wifi_version'], row.values['max_rate']),
                         ('WPA2', '802.11ax', 72.2))
        self.assertNotIn('beacon_loss', row.values)
        # The probe already reads every attribute, so diagnostics must not read them again.
        self.assertEqual([c for c, _ in self.rpc_calls].count('read_attribute'), 1)
        self.node = wifi_node(**{'0/54/5': 15, '0/54/6': 195, '0/54/0': 'qrvM3e4A'})
        row = await self.driver.observe(device, config, False)
        self.assertAlmostEqual(row.values['beacon_loss'], 5)
        self.assertEqual(row.values['bssid_changed'], 1)
        self.node = wifi_node(**{'0/54/5': 0, '0/54/6': 1})
        self.assertNotIn('beacon_loss', (await self.driver.observe(device, config, False)).values)
        for error, source in [(OSError('refused'), INFRASTRUCTURE), (TimeoutError(), ACTIVE),
                              (RuntimeError('Matter Server closed connection'), INFRASTRUCTURE),
                              (RuntimeError('Node is not available'), ACTIVE)]:
            self.driver.rpc = AsyncMock(side_effect=error)
            with self.subTest(repr(error)):
                self.assertEqual((await self.driver.observe(device, config, False)).source, source)

    async def test_home_assistant_units_are_kept_separate(self):
        device = (await self.devices())['ha:esp']
        self.ha.states = {
            'sensor.esp_wifi_signal': dict(state='-67', attributes=dict(unit_of_measurement='dBm'),
                                           last_reported='2026-01-01T00:00:00+00:00'),
            'sensor.esp_percent': dict(state='66', attributes=dict(unit_of_measurement='%'))}
        config = self.config(probe='none')
        await self.driver.prepare([device], config)
        row = await self.driver.observe(device, config, False)
        links = {link['neighbor']: link for link in row.links}
        self.assertEqual((row.source, row.ok), ('passive', True))
        self.assertEqual(links['sensor.esp_wifi_signal']['last_rssi'], -67)
        self.assertGreater(links['sensor.esp_wifi_signal']['age_s'], 0)
        self.assertIsNone(links['sensor.esp_percent']['last_rssi'])
        self.assertEqual(links['sensor.esp_percent']['signal_percent'], 66)
        for state in self.ha.states.values():
            state['state'] = 'unavailable'
        self.assertEqual((await self.driver.observe(device, config, False)).links, [])

    async def test_local_device_apis_are_opt_in_and_normalized(self):
        device = (await self.devices())['ha:plug']
        get = AsyncMock(side_effect=[
            network_probes.ClientError('HTTP 404'), {'wifi_sta': {'rssi': -71, 'ssid': 'Lab'}},
            {'wifi_sta': {'rssi': -72, 'ssid': 'Lab'}}])
        with patch.object(network_probes, 'get_json', get), \
                patch.object(network_probes, 'tcp_connect', AsyncMock(
                    return_value=dict(connect_ms=1.0, dns_ms=0, address='x', port=80))):
            await self.driver.observe(device, self.config(probe='tcp'), True)
            get.assert_not_awaited()
            config = self.config(probe='tcp', device_api=True)
            row = await self.driver.observe(device, config, True)
            self.assertEqual((row.links[0]['last_rssi'], row.values['ssid']), (-71, 'Lab'))
            await self.driver.observe(device, config, True)
        self.assertEqual([call.args[0] for call in get.await_args_list], [
            'http://192.0.2.9/rpc/WiFi.GetStatus', 'http://192.0.2.9/status', 'http://192.0.2.9/status'])
        with patch.object(network_probes, 'get_json', AsyncMock(return_value={'StatusSTS': {'Wifi': {
                'RSSI': 84, 'Signal': -58, 'SSId': 'Lab', 'BSSId': 'AA:BB:CC:DD:EE:FF', 'Channel': 6,
                'LinkCount': 3}}})):
            data = await self.driver.vendor_status({**device, 'vendor': 'tasmota'}, 2)
        self.assertEqual((data['rssi'], data['percent'], data['reconnects']), (-58, 84, 3))

    async def test_real_tcp_and_http_probes_on_a_local_server(self):
        async def page(request):
            return web.Response(body=b'x'*200000, status=401)

        async def redirect(request):
            raise web.HTTPFound('http://192.0.2.200/')
        app = web.Application()
        app.router.add_get('/data', page)
        app.router.add_get('/redirect', redirect)
        async with TestServer(app) as local:
            result = await network_probes.tcp_connect('127.0.0.1', local.port, 2)
            self.assertGreater(result['connect_ms'], 0)
            result = await network_probes.http_get(str(local.make_url('/data')), 5, 10**6)
            self.assertEqual((result['status'], result['bytes'], result['truncated']), (401, 200000, False))
            self.assertLessEqual(result['ttfb_ms'], result['total_ms'])
            result = await network_probes.http_get(str(local.make_url('/data')), 5, 1024)
            self.assertTrue(result['truncated'])
            result = await network_probes.http_get(str(local.make_url('/redirect')), 5, 1024)
            self.assertEqual(result['status'], 302)
            with self.assertRaises(PermissionError):
                await network_probes.get_json(str(local.make_url('/data')), 2)
            port = local.port
            config = self.config(targets=f'Local = 127.0.0.1:{port}', probe='http', http_path='/data')
            device = next(d for d in await self.driver.discover(config) if d['id'].startswith('host:'))
            row = await self.driver.observe(device, config, False)
            self.assertEqual((row.ok, row.values['http_status']), (True, 401))
        with self.assertRaises(OSError):
            await network_probes.tcp_connect('127.0.0.1', port, 3)

    def test_icmp_packets_are_validated(self):
        token = b'12345678'
        for family, reply_type in [(socket.AF_INET, 0), (socket.AF_INET6, 129)]:
            packet = network_probes.echo_packet(family, 1, 513, token, 56)
            reply = bytes([reply_type])+packet[1:]
            self.assertEqual(network_probes.parse_reply(family, reply, token, False), (513, None))
            for other in (packet, reply[:12], b'', reply.replace(token, b'abcdefgh')):
                self.assertIsNone(network_probes.parse_reply(family, other, token, False))
        packet = network_probes.echo_packet(socket.AF_INET, 1, 2, token, 57)
        self.assertEqual(network_probes.checksum(packet), 0)

    async def test_operations_validate_ranges_and_explain_scan_permissions(self):
        config = self.config()
        for operation, parameters in [
                ('ping', {'host': 'http://x', 'count': 1}), ('ping', {'host': '192.0.2.1', 'count': 101}),
                ('ping', {'host': '192.0.2.1', 'count': 100, 'spacing_ms': 1000}),
                ('tcp', {'host': '192.0.2.1', 'port': 0}), ('http', {'host': 'x', 'scheme': 'file'}),
                ('http', {'host': 'x', 'path': 'bad'}), ('access_points', {'interface': '../x'}),
                ('shell', {})]:
            with self.subTest(operation=operation, parameters=parameters), self.assertRaises(ValueError):
                await self.driver.execute('', operation, parameters, 5, config)
        self.ha.supervisor_responses = {
            '/network/info': dict(interfaces=[dict(interface='wlan0', type='wireless')]),
            '/network/interface/wlan0/accesspoints': HAError('no', 'forbidden')}
        with self.assertRaisesRegex(ValueError, 'hassio_role: manager'):
            await self.driver.execute('', 'access_points', {}, 5, config)
        self.ha.supervisor_responses['/network/interface/wlan0/accesspoints'] = dict(accesspoints=[
            dict(ssid='Lab', mac='AA', frequency=2437, signal=70),
            dict(ssid='Lab5', mac='BB', frequency=5180, signal=90)])
        result = await self.driver.execute('', 'access_points', {}, 5, config)
        self.assertEqual([p['channel'] for p in result['access_points']], [36, 6])
        self.assertEqual(await self.driver.channels(), [('Wi-Fi (Lab, Matter Wi-Fi device)', 6)])


# --- App integration ------------------------------------------------------------------------

class AppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.shared, self.lock = {'running': False}, asyncio.Lock()
        self.ha = FakeHA()
        self.ha.events['mqtt/subscribe'] = HAError('Unknown command.', 'unknown_command')
        self.matter_started = asyncio.Event()
        self.finish_matter = asyncio.Event()

        async def rpc(command, args=None, timeout=15, **_):
            if command == 'get_nodes':
                return [wifi_node(**{'0/53/0': 15})]
            return {path: -50 for path in args['attribute_path']}

        async def matter_devices():
            return [dict(id='5', name='Bulb', ha_device_id=None, available=True)]

        async def start_matter(request):
            self.matter_started.set()
            await self.finish_matter.wait()
            return web.json_response({})
        app = web.Application()
        app.router.add_post('/api/start', start_matter)
        app.router.add_get('/api/commands', lambda request: web.json_response({}))
        self.protocols = install(app, rpc, matter_devices, self.shared, self.lock,
                                 self.folder.name, self.ha)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        self.finish_matter.set()
        await self.client.close()
        for manager in self.protocols.managers.values():
            manager.storage.db.close()
        self.folder.cleanup()

    async def get(self, path, status=200):
        response = await self.client.get('/api/protocol/'+path)
        self.assertEqual(response.status, status, await response.text())
        return await response.json()

    async def post(self, path, body, status=200):
        response = await self.client.post('/api/protocol/'+path, json=body)
        self.assertEqual(response.status, status, await response.text())
        return await response.json()

    async def test_each_protocol_has_its_own_configuration_and_database(self):
        for name in ('bluetooth', 'zigbee', 'wifi'):
            data = await self.get(name+'/config')
            self.assertEqual(data['definition']['protocol'], name)
            self.assertEqual((await self.get(name+'/status'))['samples'], [])
            self.assertEqual(await self.get(name+'/history'), [])
            self.assertIsInstance(await self.get(name+'/environment'), list)
            self.assertTrue((Path(self.folder.name)/(name+'.sqlite')).exists())
        await self.post('wifi/config', dict(action='save', name='Test', config={'interval': 3}))
        self.assertTrue((Path(self.folder.name)/'config_wifi.json').exists())
        self.assertFalse((Path(self.folder.name)/'config.json').exists())

    async def test_errors_and_assets(self):
        await self.get('unknown/status', 404)
        for path in ('wifi/unknown', 'all/unknown', 'wifi/export?id=missing'):
            response = await self.client.get('/api/protocol/'+path)
            self.assertIn(response.status, (400, 404))
        await self.post('wifi/start', {'config': {}}, 400)
        await self.post('wifi/config', {'action': 'save', 'config': {'interval': 0}}, 400)
        self.assertEqual((await self.client.post('/api/protocol/wifi/start', data='{')).status, 400)
        for asset in ('protocols.js', 'protocols.css'):
            response = await self.client.get('/'+asset)
            self.assertEqual((response.status, response.headers['Cache-Control']), (200, 'no-cache'))

    async def test_matter_and_wifi_never_read_matter_devices_together(self):
        config = {'device_ids': ['matter:5'], 'probe': 'matter', 'interval': .1, 'termination': 'manual'}
        for busy in ('running', 'framework_active'):
            self.shared[busy] = True
            error = await self.post('wifi/start', {'config': config}, 400)
            self.assertIn('Matter experiment', error['error'])
            await self.post('wifi/execute', dict(id='matter:5', operation='radio'), 400)
            self.shared[busy] = False
        async with self.lock:
            await self.post('wifi/start', {'config': config}, 400)

        starting = asyncio.create_task(self.client.post('/api/start', json={}))
        await self.matter_started.wait()
        await self.post('wifi/start', {'config': config}, 400)
        self.finish_matter.set()
        self.assertEqual((await starting).status, 200)

        await self.post('wifi/start', {'config': config})
        self.assertEqual((await self.client.post('/api/start', json={})).status, 409)
        self.assertEqual((await self.client.get('/api/commands?live=1')).status, 409)
        self.assertEqual((await self.client.get('/api/commands')).status, 200)
        states = await self.get('all/states')
        self.assertEqual((states['wifi'], states['matter']), ('Running', 'Idle'))
        await eventually(lambda: self.protocols.managers['wifi'].buffer)
        await self.post('wifi/stop', {})
        self.assertEqual((await self.client.post('/api/start', json={})).status, 200)
        run = (await self.get('wifi/history'))[0]
        for kind in ('csv', 'json', 'zip'):
            response = await self.client.get(f"/api/protocol/wifi/export?id={run['id']}&format={kind}")
            self.assertEqual(response.status, 200)
        await self.post('wifi/delete', {'id': run['id']})

    async def test_channel_overview_compares_known_networks(self):
        data = await self.get('all/overview')
        self.assertEqual({band['technology'] for band in data['bands']}, {'BLE', '802.15.4', 'Wi-Fi'})
        self.assertIn('does not measure', data['note'])

    def test_nominal_channel_overlap(self):
        def overlaps(*networks):
            return coexistence([(str(i), *network) for i, network in enumerate(networks)])['overlaps']
        self.assertEqual(overlaps(('Wi-Fi', 6), ('802.15.4', 17))[0]['overlap_mhz'], 2)
        self.assertEqual(overlaps(('Wi-Fi', 6), ('802.15.4', 25)), [])
        self.assertEqual(overlaps(('Wi-Fi', 1), ('Wi-Fi', 6)), [])
        self.assertEqual(len(overlaps(('802.15.4', 26), ('BLE', 39))), 1)
        self.assertEqual(coexistence([('x', 'Wi-Fi', 36), ('y', '802.15.4', None)])['bands'], [])


if __name__ == '__main__':
    unittest.main()
