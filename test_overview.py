import asyncio, json, sqlite3, unittest
from types import SimpleNamespace
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from experiment_storage import Storage
import thread_overview as overview


def sample(distance, ok=True, rssi=-70, lqi=3, source='remote_read', warmup=False, timeout=False, neighbor='111', **extra):
    return dict(timestamp='2026-01-01T00:00:00+00:00', node_id='1', source=source, ok=ok, timeout=timeout, warmup=warmup,
                elapsed_ms=50 if ok and source == 'remote_read' else None, actual_interval_s=1.0, error=None if ok else 'Read failed',
                conditions={'distance_m': distance}, neighbors=[{'neighbor': neighbor, 'last_rssi': rssi, 'lqi': lqi}] if ok else [],
                raw={'padding': 'x' * 200}, measurements=[], **extra)


def legacy(seconds, ok=True, rssi=-95, lqi=0, node='1', error=None):
    return dict(timestamp=f'2026-01-02T00:00:{seconds:02d}+00:00', node_id=node, distance_m=10, ok=ok, elapsed_ms=120.0, error=error,
                interval_s=2.0, neighbors=[{'neighbor': '111', 'last_rssi': rssi, 'lqi': lqi}, {'neighbor': '333', 'last_rssi': 127, 'lqi': None}] if ok else [])


class DistanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = sqlite3.connect(':memory:'); self.addCleanup(self.db.close)
        self.storage = Storage(self.db)
        self.db.execute('CREATE TABLE samples (session TEXT, payload TEXT)')
        self.db.execute('CREATE TABLE runs (session TEXT PRIMARY KEY, payload TEXT)')
        self.storage.save_run(dict(id='a', name='Walk test', started_at='2026-01-01T00:00:00+00:00', state='Completed',
                                   configuration={'interval': 1.0}))
        rows = [sample(1, rssi=-60), sample(1, rssi=-62), sample(1, rssi=-64), sample(1, ok=False, timeout=True),
                sample(1, rssi=-10, warmup=True), sample(1, rssi=-5, source='matter_cache'),
                sample(5, rssi=-80, lqi=1), sample(5, rssi=-82, lqi=1), sample(5, rssi=-90, lqi=0, neighbor='222')]
        for row in rows:
            self.storage.add('a', row)
        for row in [legacy(0), legacy(2, ok=False, error='TimeoutError'), legacy(1, node='2')]:
            self.db.execute('INSERT INTO samples VALUES (?,?)', ('L', json.dumps(row)))
        self.db.execute('INSERT INTO runs VALUES (?,?)', ('L', json.dumps({'started_at': '2026-01-02T00:00:00+00:00', 'interval_s': 2.0})))
        self.db.commit()
        self.analysis = overview.DistanceAnalysis(self.storage)

    async def test_groups_reads_and_links_by_recorded_distance(self):
        report = await self.analysis.report('1')
        rows = {row['distance_m']: row for row in report['distances']}
        self.assertEqual(sorted(rows), [1.0, 5.0, 10.0])
        near = rows[1.0]
        # Warm-up and cache snapshots are neither reads nor link measurements.
        self.assertEqual((near['reads'], near['successful'], near['timeouts']), (4, 3, 1))
        self.assertEqual(near['success_rate'], 75)
        self.assertEqual(near['links']['111']['rssi']['mean'], -62)
        self.assertEqual(near['links']['111']['rssi']['n'], 3)
        self.assertEqual(near['latency']['median'], 50)
        self.assertEqual(rows[5.0]['reads'], 3)
        self.assertEqual(rows[5.0]['links']['111']['rssi']['mean'], -81)
        self.assertEqual(rows[5.0]['links']['222']['lqi']['mean'], 0)
        far = rows[10.0]  # Compatibility-tool run; its other node and invalid RSSI 127 are ignored.
        self.assertEqual((far['reads'], far['successful'], far['timeouts']), (2, 1, 1))
        self.assertEqual(far['links']['111']['rssi']['n'], 1)
        self.assertNotIn('333', far['links'])
        self.assertEqual(report['neighbors'][0]['neighbor'], '111')
        old = next(t for t in report['timeline'] if t['session'] == 'legacy:L')
        self.assertEqual([p['success_rate'] for p in old['points']], [100, 0])
        self.assertEqual(old['points'][1]['timeouts'], 1)
        rates = {row['requested_s']: row for row in report['rates']['intervals']}
        self.assertEqual(rates[1.0]['reads'], 7)
        self.assertEqual(rates[2.0]['achieved_median_s'], 2)
        self.assertEqual({s['kind'] for s in report['sessions']}, {'framework', 'legacy'})

    async def test_excluded_runs_new_samples_and_deleted_runs(self):
        report = await self.analysis.report('1', {'L'})
        self.assertNotIn(10.0, [row['distance_m'] for row in report['distances']])
        self.assertFalse(next(s for s in report['sessions'] if s['id'] == 'L')['included'])
        cached = self.analysis.cache['1'][('framework', 'a')]
        self.storage.add('a', sample(5, rssi=-84, lqi=1))
        report = await self.analysis.report('1')
        self.assertIs(self.analysis.cache['1'][('framework', 'a')], cached)  # Extended, not rebuilt.
        self.assertEqual(next(r for r in report['distances'] if r['distance_m'] == 5.0)['reads'], 4)
        self.storage.delete('a')
        report = await self.analysis.report('1')
        self.assertEqual([row['distance_m'] for row in report['distances']], [10.0])


class TimelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeline_filters_sources_nodes_runs_and_preserves_read_failures(self):
        db = sqlite3.connect(':memory:'); self.addCleanup(db.close)
        storage = Storage(db)
        rows = [sample(None, rssi=-60), sample(None, ok=False, timeout=True),
                sample(None, rssi=-80, source='matter_report'), sample(None, rssi=-5, source='matter_cache'),
                sample(None, rssi=-10, warmup=True), sample(None, rssi=127, lqi=9),
                sample(None, rssi=-90, neighbor='222')]
        for i, row in enumerate(rows):
            row['timestamp'] = f'2026-01-01T00:00:{i:02d}+00:00'
            storage.add('a', row)
        invalid = sample(None); invalid['timestamp'] = 'invalid'
        storage.add('a', invalid)
        other = sample(1); other['node_id'] = '2'; storage.add('a', other)
        storage.add('b', sample(1, rssi=-30))
        analysis = overview.DistanceAnalysis(storage)
        report = await analysis.report('1', {'b'})
        self.assertEqual(len(report['timeline']), 1)
        timeline = report['timeline'][0]
        self.assertEqual(timeline['session'], 'framework:a')
        points = timeline['points']
        self.assertEqual([p['timestamp'] - points[0]['timestamp'] for p in points], [0, 1, 2, 5, 6])
        self.assertEqual([p['reads'] for p in points], [1, 1, 0, 1, 1])
        self.assertEqual(points[1]['success_rate'], 0)
        self.assertEqual(points[1]['timeouts'], 1)
        self.assertEqual(points[1]['links'], {})
        self.assertIsNone(points[2]['success_rate'])
        self.assertEqual(points[2]['links']['111']['rssi']['mean'], -80)
        self.assertEqual(points[3]['links'], {})  # Invalid radio measurements still count as a read.
        self.assertEqual(set(points[4]['links']), {'222'})
        storage.add('a', sample(1, rssi=-62))
        report = await analysis.report('1', {'b'})
        self.assertEqual(report['timeline'][0]['points'][0]['reads'], 2)
        storage.delete('a')
        self.assertEqual((await analysis.report('1', {'b'}))['timeline'], [])

    async def test_compaction_is_bounded_and_keeps_weighted_counts_and_statistics(self):
        session = overview.Session('framework', 'long')
        total = 2401
        start = overview.seconds('2026-01-01T00:00:00+00:00')
        for i in range(total):
            timestamp = overview.datetime.fromtimestamp(start + i, overview.timezone.utc).isoformat()
            ok = i % 3 != 0
            session.add([timestamp, 'remote_read', ok, not ok, False, 50, 1, 1,
                         [{'neighbor': '111', 'last_rssi': -60 - i % 2, 'lqi': i % 4}], None])
        timeline = session.timeline.result('framework:long')
        self.assertLessEqual(len(timeline['points']), overview.Timeline.LIMIT)
        self.assertGreater(timeline['interval_s'], 1)
        self.assertEqual(sum(p['reads'] for p in timeline['points']), total)
        successful = sum(i % 3 != 0 for i in range(total))
        self.assertEqual(sum(p['successful'] for p in timeline['points']), successful)
        self.assertEqual(sum(p['timeouts'] for p in timeline['points']), total - successful)
        stats = overview.Stats()
        for p in timeline['points']:
            rssi = p['links'].get('111', {}).get('rssi')
            if rssi:
                stats.n += rssi['n']; stats.total += rssi['n'] * rssi['mean']
        self.assertEqual(stats.n, successful)
        self.assertAlmostEqual(stats.total / stats.n, sum(-60 - i % 2 for i in range(total) if i % 3 != 0) / successful)
        for point in timeline['points']:
            self.assertAlmostEqual(point['success_rate'], 100 * point['successful'] / point['reads'])


class AccessTests(unittest.TestCase):
    def test_catalog_groups_values_events_and_sleep(self):
        node = {'node_id': 9, 'available': True, 'attributes': {
            '0/29/1': [29, 40, 53, 70], '1/29/1': [29, 1026], '0/40/1': 'IKEA', '0/40/65530': [0, 1],
            '1/1026/0': 2150, '1/1026/65531': [0, 1, 65528, 65529, 65531],
            '0/53/0': 15, '0/53/1': 2, '0/70/0': 3600, '0/70/1': 2000, '0/70/65532': 5}}
        result = overview.access_summary(node)
        clusters = {(c['endpoint'], c['name']): c for c in result['clusters']}
        temperature = clusters[(1, 'TemperatureMeasurement')]
        self.assertEqual(temperature['group'], 'application')
        measured = {a['name']: a for a in temperature['attributes']}
        self.assertEqual(measured['MeasuredValue']['readable'], '21.5 °C')
        self.assertFalse(measured['MinMeasuredValue']['cached'])
        basic = clusters[(0, 'BasicInformation')]
        self.assertEqual((basic['group'], basic['event_source']), ('metadata', 'advertised'))
        self.assertEqual([e['name'] for e in basic['events']], ['StartUp', 'ShutDown'])
        self.assertEqual(clusters[(0, 'ThreadNetworkDiagnostics')]['event_source'], 'sdk')
        self.assertEqual(result['thread']['role_name'], 'Sleepy end device')
        self.assertTrue(result['icd']['check_in'] and result['icd']['long_idle'])
        self.assertEqual(result['counts']['events'], 2)


class ObserverTests(unittest.IsolatedAsyncioTestCase):
    async def test_observation_counts_only_forwarded_reports_of_the_selected_node(self):
        commands = []

        async def socket(request):
            ws = web.WebSocketResponse(); await ws.prepare(request)
            message = await ws.receive_json(); commands.append(message['command'])
            await ws.send_json({'message_id': message['message_id'], 'result': []})
            for data in ([1, '1/1026/0', 2150], [2, '1/1026/0', 1], [1, '1/1026/0', 2160]):
                await ws.send_json({'event': 'attribute_updated', 'data': data})
            await ws.send_json({'event': 'node_event', 'data': {'node_id': 1, 'endpoint_id': 0, 'cluster_id': 40, 'event_id': 0, 'data': {}}})
            async for ignored in ws:
                pass
            return ws
        app = web.Application(); app.router.add_get('/ws', socket)
        db = sqlite3.connect(':memory:'); self.addCleanup(db.close)
        async with TestServer(app) as fixture:
            observer = overview.ReportObserver(str(fixture.make_url('/ws')).replace('http:', 'ws:'), db)
            observer.start('1', 1)
            for _ in range(100):
                if observer.window['events']:
                    break
                await asyncio.sleep(.02)
            await observer.stop()
        self.assertEqual(commands, ['start_listening'])
        summary = observer.summary('1')
        self.assertFalse(summary['active'])
        self.assertEqual(summary['end_reason'], 'Stopped by user')
        self.assertEqual([(a['name'], a['count']) for a in summary['attributes']],
                         [('Endpoint 1 · TemperatureMeasurement.MeasuredValue', 2)])
        self.assertEqual(summary['attributes'][0]['value'], '2160')
        self.assertEqual(summary['events'][0]['name'], 'Endpoint 0 · BasicInformation.StartUp')
        self.assertGreater(summary['listening_s'], 0)
        self.assertTrue(db.execute("SELECT 1 FROM thread_observations WHERE node='1'").fetchone())


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_validate_input_and_never_command_devices(self):
        db = sqlite3.connect(':memory:'); self.addCleanup(db.close); storage = Storage(db)
        storage.add('a', sample(3))
        manager = SimpleNamespace(storage=storage, run=None, active=False, elapsed=lambda: 0)
        calls = []

        async def rpc(command, args=None, timeout=15, **kw):
            calls.append(command)
            return [{'node_id': 1, 'available': True, 'attributes': {'0/40/1': 'IKEA'}}]
        app = web.Application()
        overview.install(app, manager, rpc, {'running': False}, 'ws://unused')
        async with TestClient(TestServer(app)) as client:
            response = await client.get('/api/thread/analysis?id=1')
            body = await response.json()
            self.assertEqual(response.status, 200)
            self.assertEqual(body['distances'][0]['distance_m'], 3.0)
            self.assertFalse(body['run']['active'])
            self.assertEqual((await client.get('/api/thread/analysis?id=abc')).status, 400)
            response = await client.get('/api/thread/access?id=1')
            self.assertEqual((await response.json())['clusters'][0]['name'], 'BasicInformation')
            self.assertEqual((await client.get('/api/thread/access?id=5')).status, 400)
            self.assertEqual((await client.post('/api/thread/observe', json={'id': '1', 'minutes': 0})).status, 400)
        self.assertEqual(set(calls), {'get_nodes'})


if __name__ == '__main__':
    unittest.main()
