import json, sqlite3, time, unittest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from experiment_storage import Storage
from ha_client import HAUnavailable
import thread_battery as battery

DAY = battery.DAY_MS
NOW = 1_780_000_000_000  # A fixed time in milliseconds.


def line(days, start, per_day, step_hours=6, t0=NOW):
    """Points from t0 - days to t0, dropping per_day percentage points per day."""
    count = int(days * 24 / step_hours)
    return [[t0 - (days - i * step_hours / 24) * DAY, start - per_day * i * step_hours / 24] for i in range(count + 1)]


class AnalysisTests(unittest.TestCase):
    def test_fit_recovers_a_linear_drain(self):
        result = battery.fit(line(10, 90, 0.5))
        self.assertAlmostEqual(result['slope'], -0.5, places=6)
        self.assertAlmostEqual(result['span_days'], 10)
        self.assertAlmostEqual(result['r2'], 1)
        self.assertIsNone(battery.fit([[NOW, 50]]))
        self.assertIsNone(battery.fit([[NOW, 50], [NOW, 49]]))  # No time span.

    def test_remaining_time_comes_from_the_trend_and_the_current_level(self):
        result = battery.analyze(line(20, 80, 1), 60, NOW)
        self.assertEqual(result['status'], 'Estimated')
        self.assertAlmostEqual(result['drain_per_day'], 1, places=6)
        self.assertAlmostEqual(result['remaining_days'], 60, places=4)
        self.assertAlmostEqual(result['empty_at'], NOW + 60 * DAY, delta=1)
        self.assertEqual(result['confidence'], 'normal')
        self.assertAlmostEqual(result['trend']['end'], 60, places=4)
        self.assertEqual(result['trend']['end_ms'], NOW)

    def test_battery_change_restarts_the_trend(self):
        before = line(10, 30, 2, t0=NOW - 10 * DAY)  # 50 -> 30, replaced, then 100 -> 95.
        after = line(10, 100, 0.5)
        result = battery.analyze(before + after, None, NOW)
        self.assertEqual(result['replaced_at'], after[0][0])
        self.assertEqual(result['fit_points'], len(after))
        self.assertAlmostEqual(result['drain_per_day'], 0.5, places=6)
        self.assertAlmostEqual(result['level'], 95)  # The latest value when there is no current state.
        self.assertAlmostEqual(result['remaining_days'], 190, places=3)

    def test_short_flat_rising_and_coarse_histories(self):
        self.assertEqual(battery.analyze([], 50, NOW)['status'], 'Not enough history')
        self.assertEqual(battery.analyze([[NOW, 50]], 50, NOW)['status'], 'Not enough history')
        short = battery.analyze(line(0.5, 80, 4, step_hours=1), 78, NOW)
        self.assertEqual(short['status'], 'Needs at least one day of history')
        self.assertIsNone(short['remaining_days'])
        self.assertIsNotNone(short['trend'])
        flat = battery.analyze(line(30, 100, 0), 100, NOW)
        self.assertEqual(flat['status'], 'No measurable drain')
        self.assertIsNone(flat['remaining_days'])
        self.assertEqual(flat['confidence'], 'low')
        rising = battery.analyze(line(10, 50, -0.5), 55, NOW)  # Slowly recharging: no drain.
        self.assertEqual(rising['status'], 'No measurable drain')
        coarse = battery.analyze([[NOW - 40 * DAY, 100], [NOW - 20 * DAY, 99.5], [NOW, 99.5]], 99.5, NOW)
        self.assertEqual(coarse['status'], 'Estimated')
        self.assertEqual(coarse['confidence'], 'low')

    def test_downsample_keeps_ends_and_limit(self):
        points = line(90, 100, 0.2, step_hours=1)
        reduced = battery.downsample(points, 100)
        self.assertLessEqual(len(reduced), 100)
        self.assertEqual(reduced[0], points[0]); self.assertEqual(reduced[-1], points[-1])
        self.assertEqual([p[0] for p in reduced], sorted(p[0] for p in reduced))
        self.assertEqual(battery.downsample(points[:10], 100), points[:10])

    def test_time_and_value_parsing(self):
        self.assertEqual(battery.to_ms(1_700_000_000), 1_700_000_000_000)
        self.assertEqual(battery.to_ms(1_700_000_000_000), 1_700_000_000_000)
        self.assertEqual(battery.to_ms('2026-01-01T00:00:00Z'), battery.to_ms('2026-01-01T00:00:00+00:00'))
        self.assertIsNone(battery.to_ms('soon')); self.assertIsNone(battery.to_ms(None)); self.assertIsNone(battery.to_ms(True))
        self.assertEqual(battery.percent('87'), 87); self.assertIsNone(battery.percent('unavailable')); self.assertIsNone(battery.percent(130))


class CountTests(unittest.TestCase):
    def test_counts_successful_reads_in_the_period_per_node(self):
        db = sqlite3.connect(':memory:'); self.addCleanup(db.close)
        storage = Storage(db)
        for timestamp, ok, source, node in [('2026-02-01T00:00:00+00:00', True, 'remote_read', '1'),
                                             ('2026-02-02T00:00:00+00:00', True, 'remote_read', '1'),
                                             ('2026-02-02T00:00:00+00:00', False, 'remote_read', '1'),
                                             ('2026-02-02T00:00:00+00:00', True, 'matter_report', '1'),
                                             ('2026-01-01T00:00:00+00:00', True, 'remote_read', '1'),
                                             ('2026-02-02T00:00:00+00:00', True, 'remote_read', '2')]:
            storage.add('run', dict(timestamp=timestamp, node_id=node, source=source, ok=ok, elapsed_ms=50))
        self.assertEqual(battery.counts(db, '2026-01-15T00:00:00+00:00'), {'1': 2, '2': 1})
        db.execute('CREATE TABLE samples (session TEXT, payload TEXT)')
        db.execute('INSERT INTO samples VALUES (?,?)', ('L', json.dumps(dict(timestamp='2026-02-03T00:00:00+00:00', node_id=2, ok=True))))
        self.assertEqual(battery.counts(db, '2026-01-15T00:00:00+00:00'), {'1': 2, '2': 2})
        self.assertEqual(battery.counts(sqlite3.connect(':memory:'), '2026', close=True), {})  # No tables yet.


class FakeHA:
    def __init__(self, now_ms, fail=False):
        self.now = now_ms; self.fail = fail; self.calls = []
        start = now_ms - 10 * DAY
        self.statistics = [{'start': start + h * 3600000, 'mean': 80 - h / 24} for h in range(10 * 24 - 2)]
        self.states = [
            {'entity_id': 'sensor.door_battery', 'state': '70', 'attributes': {'device_class': 'battery', 'unit_of_measurement': '%'}},
            {'entity_id': 'sensor.door_battery_voltage', 'state': '2.9', 'attributes': {'device_class': 'voltage', 'unit_of_measurement': 'V'}},
            {'entity_id': 'binary_sensor.door', 'state': 'off', 'attributes': {'device_class': 'door'}},
            {'entity_id': 'sensor.plug_power', 'state': '5', 'attributes': {'device_class': 'power', 'unit_of_measurement': 'W'}},
            {'entity_id': 'sensor.leak_battery', 'state': 'unavailable', 'attributes': {'device_class': 'battery', 'unit_of_measurement': '%'}}]

    async def registries(self):
        if self.fail:
            raise HAUnavailable('Home Assistant API is not configured')
        entities = [dict(entity_id='sensor.door_battery', device_id='ha-door'), dict(entity_id='sensor.door_battery_voltage', device_id='ha-door'),
                    dict(entity_id='binary_sensor.door', device_id='ha-door'), dict(entity_id='sensor.plug_power', device_id='ha-plug'),
                    dict(entity_id='sensor.leak_battery', device_id='ha-leak'), dict(entity_id='sensor.old', device_id='ha-door', disabled_by='user')]
        return [], entities, []

    async def call(self, command, timeout=15, **data):
        self.calls.append((command, data))
        if command == 'get_states':
            return self.states
        if command == 'recorder/statistics_during_period':
            return {'sensor.door_battery': self.statistics}
        if command == 'history/history_during_period':
            s = self.now / 1000
            return {'sensor.door_battery': [{'s': '71', 'lu': s - 3 * 3600}, {'s': '70', 'lu': s - 1800}],
                    'binary_sensor.door': [{'s': 'off', 'lu': s - 9 * 86400}, {'s': 'on', 'lu': s - 3600}, {'s': 'unavailable', 'lu': s - 3000},
                                           {'s': 'off', 'lu': s - 2000}],
                    'sensor.leak_battery': [{'s': 'unavailable', 'lu': s - 86400}]}
        raise AssertionError(command)


DEVICES = [dict(id='5', name='Door', area='Hall', manufacturer='Acme', product_name='Contact', ha_device_id='ha-door', thread=True, power_source='Battery'),
           dict(id='6', name='Plug', ha_device_id='ha-plug', thread=True, power_source='Wired'),
           dict(id='7', name='Leak', ha_device_id='ha-leak', thread=True, power_source='Battery', battery_percent=45.5),
           dict(id='8', name='Button', ha_device_id=None, thread=True, power_source='Battery', battery_percent=None)]


class BuildTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = sqlite3.connect(':memory:'); self.addCleanup(self.db.close)
        storage = Storage(self.db)
        now = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime())
        for ok in (True, True, False):
            storage.add('run', dict(timestamp=now, node_id='5', source='remote_read', ok=ok, elapsed_ms=50))

    async def discover(self):
        return [dict(d) for d in DEVICES]

    async def test_rows_combine_statistics_history_current_value_and_counts(self):
        ha = FakeHA(time.time() * 1000)
        result = await battery.BatteryAnalysis(ha, self.discover, self.db).report(30)
        self.assertIsNone(result['ha_error'])
        self.assertEqual([d['id'] for d in result['devices']], ['5', '7', '8'])  # The wired plug is left out.
        door, leak, button = result['devices']
        self.assertEqual(door['entity_id'], 'sensor.door_battery')
        self.assertEqual(door['level'], 70); self.assertEqual(door['source'], 'Home Assistant')
        self.assertEqual(door['voltage'], {'value': '2.9', 'unit': 'V'})
        self.assertEqual(door['status'], 'Estimated')
        self.assertAlmostEqual(door['drain_per_day'], 1, delta=0.1)
        self.assertAlmostEqual(door['remaining_days'], 70, delta=8)
        times = [p[0] for p in door['points']]
        self.assertEqual(times, sorted(times))
        self.assertEqual(door['points'][-1][1], 70)  # Raw history after the last hourly statistic.
        # One battery change and two door changes; the first entry of each is the starting state and
        # unavailable states are not values sent by the device.
        self.assertEqual(door['samples'], {'app_reads': 2, 'ha_changes': 3, 'ha_since_ms': door['samples']['ha_since_ms']})
        self.assertEqual(leak['level'], 45.5); self.assertEqual(leak['source'], 'Matter Server cache')
        self.assertEqual(leak['status'], 'Not enough history')
        self.assertIn('Home Assistant has no recorded battery values in this period.', leak['notes'])
        self.assertIsNone(button['entity_id']); self.assertIsNone(button['samples']['ha_changes'])
        self.assertTrue(any('No battery sensor' in n for n in button['notes']))
        stats = next(data for command, data in ha.calls if command == 'recorder/statistics_during_period')
        self.assertEqual(stats['statistic_ids'], ['sensor.door_battery', 'sensor.leak_battery'])
        self.assertEqual(stats['period'], 'hour')
        history = next(data for command, data in ha.calls if command == 'history/history_during_period')
        self.assertNotIn('sensor.old', history['entity_ids']); self.assertNotIn('sensor.plug_power', history['entity_ids'])
        # A repeated request within a minute is answered from the cache.
        await battery.BatteryAnalysis(ha, self.discover, self.db).report(30)
        calls = len(ha.calls); analysis = battery.BatteryAnalysis(ha, self.discover, self.db)
        await analysis.report(365); await analysis.report(365)
        self.assertEqual(len(ha.calls), calls + 3)
        self.assertEqual(ha.calls[-2][1]['period'], 'day')

    async def test_without_home_assistant_the_cached_level_is_still_shown(self):
        result = await battery.BatteryAnalysis(FakeHA(time.time() * 1000, fail=True), self.discover, self.db).report(7)
        self.assertIn('not configured', result['ha_error'])
        self.assertEqual([d['id'] for d in result['devices']], ['5', '7', '8'])
        self.assertEqual(result['devices'][1]['level'], 45.5)
        self.assertTrue(all('Home Assistant is unavailable, so there is no history.' in d['notes'] for d in result['devices']))

    async def test_file_database_is_counted_on_a_read_only_connection(self):
        import os, tempfile
        folder = tempfile.mkdtemp(); path = os.path.join(folder, 'experiments.sqlite')
        db = sqlite3.connect(path); Storage(db).add('run', dict(timestamp='2099-01-01T00:00:00+00:00', node_id='5', source='remote_read', ok=True, elapsed_ms=50)); db.commit()
        try:
            analysis = battery.BatteryAnalysis(None, None, db)
            self.assertEqual(await analysis.app_reads('2026-01-01T00:00:00+00:00'), {'5': 1})
        finally:
            db.close(); os.remove(path); os.rmdir(folder)


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_route_validates_days_and_refreshes(self):
        db = sqlite3.connect(':memory:'); self.addCleanup(db.close)
        ha = FakeHA(time.time() * 1000)

        async def discover():
            return [dict(d) for d in DEVICES]
        app = web.Application(); battery.install(app, ha, discover, db)
        client = TestClient(TestServer(app)); await client.start_server(); self.addAsyncCleanup(client.close)
        for query in ('days=5', 'days=x'):
            response = await client.get('/api/thread/battery?' + query)
            self.assertEqual(response.status, 400)
        response = await client.get('/api/thread/battery?days=7')
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())['days'], 7)
        calls = len(ha.calls)
        await client.get('/api/thread/battery?days=7'); self.assertEqual(len(ha.calls), calls)
        await client.get('/api/thread/battery?days=7&refresh=1'); self.assertGreater(len(ha.calls), calls)
        self.assertFalse(any(c[0].startswith(('call_service', 'execute_script')) for c in ha.calls))

        async def broken():
            raise RuntimeError('Matter Server is unavailable')
        app = web.Application(); battery.install(app, ha, broken, db)
        client = TestClient(TestServer(app)); await client.start_server(); self.addAsyncCleanup(client.close)
        response = await client.get('/api/thread/battery')
        self.assertEqual(response.status, 502)
        self.assertIn('Matter Server', (await response.json())['error'])


if __name__ == '__main__':
    unittest.main()
