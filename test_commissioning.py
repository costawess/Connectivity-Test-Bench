import asyncio, json, logging, unittest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from ha_client import HAUnavailable
import matter_commissioning as mc

QR = 'MT:Y.K9042C00KA0648G00'      # The SDK's test device.
MANUAL = '34970112332'             # The same device's manual pairing code.
OTHER = '12345678902'              # Another valid manual code.
FABRIC = 0x2906C908D115D362


class FakeMatter:
    def __init__(self, bluetooth=True, fail=(), delay=0):
        self.calls = []; self.fail = set(fail); self.delay = delay
        self.nodes = [{'node_id': 1, 'available': True}, {'node_id': 2, 'available': False}]
        self.info = {'compressed_fabric_id': FABRIC, 'bluetooth_enabled': bluetooth, 'thread_credentials_set': False, 'wifi_credentials_set': True}

    async def __call__(self, command, args=None, timeout=15, include_server_info=False):
        self.calls.append((command, args, timeout))
        await asyncio.sleep(self.delay)
        if command == 'get_nodes':
            result = list(self.nodes)
        elif command == 'commission_with_code':
            if args['code'] in self.fail:
                raise RuntimeError(f'Commissioning with code {args["code"]} failed')
            node = {'node_id': max(n['node_id'] for n in self.nodes) + 1, 'available': True}
            self.nodes.append(node); result = node
        elif command == 'remove_node':
            self.nodes = [n for n in self.nodes if n['node_id'] != args['node_id']]; result = None
        elif command == 'set_thread_dataset':
            self.info['thread_credentials_set'] = True; result = None
        else:
            raise AssertionError(command)
        return (result, self.info) if include_server_info else result

    def commissioned(self):
        return [c[1]['code'] for c in self.calls if c[0] == 'commission_with_code']


class FakeHA:
    def __init__(self, matter=None, appear_after=0, fail=False):
        self.matter = matter; self.appear_after = appear_after; self.fail = fail; self.calls = []; self.polls = 0

    async def call(self, command, timeout=15, **data):
        self.calls.append((command, data))
        if self.fail:
            raise HAUnavailable('Home Assistant API is not configured')
        if command == 'config/device_registry/list':
            self.polls += 1
            if self.polls <= self.appear_after:
                return []
            return [{'id': f'ha-{n["node_id"]}', 'identifiers': [['matter', f'deviceid_{FABRIC:016X}-{n["node_id"]:016X}-MatterNodeDevice']]}
                    for n in self.matter.nodes]
        if command == 'config/device_registry/update':
            return {}
        if command == 'thread/list_datasets':
            return {'datasets': [{'dataset_id': 'A', 'network_name': 'Other', 'channel': 20, 'preferred': False},
                                 {'dataset_id': 'B', 'network_name': 'Home', 'channel': 15, 'preferred': True}]}
        if command == 'thread/get_dataset_tlv':
            return {'tlv': '0e080000000000010000' + data['dataset_id']}
        raise AssertionError(command)


async def finished(commissioning):
    await asyncio.wait_for(commissioning.task, 5)


class CodeTests(unittest.TestCase):
    def test_qr_and_manual_codes_are_validated(self):
        self.assertEqual(mc.parse_code(' mt:y.k9042c00ka0648g00 '), ('qr', QR))
        self.assertEqual(mc.parse_code('3497-011-2332'), ('manual', MANUAL))
        self.assertEqual(mc.parse_code('3497 011 2332'), ('manual', MANUAL))
        self.assertTrue(mc.verhoeff_ok(MANUAL)); self.assertFalse(mc.verhoeff_ok('34970112333'))
        for bad, reason in [('34970112331', 'check digit'), ('1234', '11 or 21'), ('MT:abc', 'QR code'),
                            ('94970112332', 'first digit'), ('hello', 'manual pairing code'), ('349701123320000000000', 'first digit')]:
            with self.assertRaisesRegex(ValueError, reason):
                mc.parse_code(bad)

    def test_lines_take_optional_names_and_report_every_bad_line(self):
        items = mc.parse_lines(f'{QR}, Kitchen sensor\n\n3497-011-2332;Front door\n{OTHER}\tDesk\n')
        self.assertEqual([(i['line'], i['code'], i['name']) for i in items],
                         [(1, QR, 'Kitchen sensor'), (3, MANUAL, 'Front door'), (4, OTHER, 'Desk')])
        with self.assertRaises(ValueError) as caught:
            mc.parse_lines(f'{MANUAL}\n3497 011 2332, again\nnonsense\n{QR},' + 'x' * 101)
        self.assertEqual(str(caught.exception).splitlines(), [
            'Line 2: this code is already in the list.',
            'Line 3: enter the QR code text (starting with MT:) or the 11- or 21-digit manual pairing code.',
            'Line 4: the name is longer than 100 characters.'])
        with self.assertRaisesRegex(ValueError, 'at least one'):
            mc.parse_lines(' \n ')
        self.assertEqual(mc.mask(QR), 'QR code ending G00'); self.assertEqual(mc.mask(MANUAL), 'Manual code ending 332')


class JobTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mc.NAME_POLL_S = 0.01
        self.shared = {'running': False, 'framework_active': False}
        self.lock = asyncio.Lock()

    def make(self, matter, ha=None):
        async def devices():
            return [{'id': '1', 'name': 'Lamp', 'area': 'Hall', 'product_name': 'Bulb', 'manufacturer': 'Acme', 'thread': True}]
        return mc.Commissioning(matter, devices, ha or FakeHA(matter), self.shared, self.lock)

    async def test_devices_are_added_in_order_named_and_codes_forgotten(self):
        matter = FakeMatter(); ha = FakeHA(matter, appear_after=2); c = self.make(matter, ha)
        with self.assertLogs('connectivity.commissioning', 'INFO') as logs:
            job = await c.start(f'{QR}, Kitchen\n{MANUAL}', None)
            self.assertEqual(job['state'], 'running')
            await finished(c)
        self.assertEqual(matter.commissioned(), [QR, MANUAL])
        self.assertTrue(all(call[1]['network_only'] is False for call in matter.calls if call[0] == 'commission_with_code'))
        self.assertTrue(all(call[2] == mc.COMMISSION_TIMEOUT_S for call in matter.calls if call[0] == 'commission_with_code'))
        public = c.public()
        self.assertEqual(public['state'], 'finished'); self.assertEqual(public['counts'], {'added': 2})
        self.assertEqual([(i['node_id'], i['named']) for i in public['items']], [('3', True), ('4', None)])
        self.assertIn(('config/device_registry/update', {'device_id': 'ha-3', 'name_by_user': 'Kitchen'}), ha.calls)
        self.assertEqual(ha.polls, 3)  # Waited until Home Assistant created the device.
        text = json.dumps(public) + '\n'.join(logs.output)
        self.assertNotIn(QR, text); self.assertNotIn(MANUAL, text)
        self.assertTrue(all(i['code'] is None for i in c.job['items']))  # Not kept after success.
        self.assertFalse(self.lock.locked())

    async def test_without_bluetooth_automatic_mode_searches_the_network_only(self):
        matter = FakeMatter(bluetooth=False); c = self.make(matter)
        await c.start(MANUAL, None); await finished(c)
        self.assertIs(next(a for cmd, a, _ in matter.calls if cmd == 'commission_with_code')['network_only'], True)
        await c.start(QR, False); await finished(c)
        self.assertIs([a for cmd, a, _ in matter.calls if cmd == 'commission_with_code'][-1]['network_only'], False)

    async def test_failures_continue_or_stop_and_can_be_retried(self):
        matter = FakeMatter(fail={MANUAL}); c = self.make(matter)
        with self.assertLogs('connectivity.commissioning', 'INFO') as logs:
            await c.start(f'{QR}\n{MANUAL}\n{OTHER}', None, continue_on_error=True); await finished(c)
        self.assertEqual([i['state'] for i in c.public()['items']], ['added', 'failed', 'added'])
        failed = c.public()['items'][1]
        self.assertEqual(failed['error'], 'Commissioning with code Manual code ending 332 failed')
        self.assertNotIn(MANUAL, '\n'.join(logs.output))
        self.assertEqual(c.public()['retryable'], 1)
        matter.fail.clear()
        job = c.retry(); await finished(c)
        self.assertEqual(len(job['items']), 1); self.assertEqual(c.public()['counts'], {'added': 1})
        self.assertEqual(matter.commissioned(), [QR, MANUAL, OTHER, MANUAL])
        matter.fail.add(QR)
        await c.start(f'{QR}\n{OTHER}', None, continue_on_error=False); await finished(c)
        self.assertEqual([i['state'] for i in c.public()['items']], ['failed', 'cancelled'])
        self.assertEqual(c.public()['retryable'], 2)
        c.clear(); self.assertIsNone(c.public())

    async def test_waiting_for_the_user_between_devices_and_stopping(self):
        matter = FakeMatter(); c = self.make(matter)
        await c.start(f'{QR}\n{MANUAL}\n{OTHER}', None, confirm_each=True)
        for _ in range(50):
            if c.job['state'] == 'waiting':
                break
            await asyncio.sleep(0.01)
        self.assertEqual([i['state'] for i in c.public()['items']], ['added', 'waiting', 'queued'])
        with self.assertRaises(mc.Conflict):
            await c.start(QR, None)  # One run at a time.
        with self.assertRaises(mc.Conflict):
            c.clear()
        c.resume()
        for _ in range(50):
            if c.job['items'][2]['state'] == 'waiting':
                break
            await asyncio.sleep(0.01)
        c.stop(); await finished(c)
        self.assertEqual([i['state'] for i in c.public()['items']], ['added', 'added', 'cancelled'])
        with self.assertRaises(mc.Conflict):
            c.resume()

    async def test_stopping_during_a_device_finishes_that_device(self):
        matter = FakeMatter(delay=0.05); c = self.make(matter)
        await c.start(f'{QR}\n{MANUAL}', None)
        await asyncio.sleep(0.01)
        c.stop()
        self.assertEqual(c.public()['state'], 'stopping')
        await finished(c)
        self.assertEqual([i['state'] for i in c.public()['items']], ['added', 'cancelled'])

    async def test_experiments_block_adding_and_removing(self):
        matter = FakeMatter(); c = self.make(matter)
        self.shared['framework_active'] = True
        with self.assertRaisesRegex(mc.Conflict, 'experiment'):
            await c.start(QR, None)
        with self.assertRaisesRegex(mc.Conflict, 'experiment'):
            await c.remove('1')
        self.shared['framework_active'] = False
        await c.start(f'{QR}\n{MANUAL}', None, confirm_each=True)
        await asyncio.sleep(0.05)
        self.shared['running'] = True  # An experiment started while the run waited.
        c.resume(); await finished(c)
        self.assertEqual(c.public()['items'][1]['state'], 'failed')
        self.assertIn('experiment', c.public()['items'][1]['error'])
        self.assertEqual(matter.commissioned(), [QR])

    async def test_naming_reports_home_assistant_problems(self):
        matter = FakeMatter(); c = self.make(matter, FakeHA(matter, fail=True))
        await c.start(f'{QR}, Kitchen', None); await finished(c)
        item = c.public()['items'][0]
        self.assertEqual((item['state'], item['named']), ('added', False))
        self.assertIn('Home Assistant could not be updated', item['name_error'])
        mc.NAME_WAIT_S, saved = 0.05, mc.NAME_WAIT_S
        try:
            c = self.make(matter, FakeHA(matter, appear_after=10 ** 6))
            await c.start(f'{MANUAL}, Door', None); await finished(c)
            self.assertIn('did not show the device', c.public()['items'][0]['name_error'])
        finally:
            mc.NAME_WAIT_S = saved

    async def test_remove_and_thread_network(self):
        matter = FakeMatter(); ha = FakeHA(matter); c = self.make(matter, ha)
        result = await c.remove('2')
        self.assertEqual(result, {'node_id': '2', 'was_available': False})
        self.assertIn(('remove_node', {'node_id': 2}, mc.REMOVE_TIMEOUT_S), matter.calls)
        with self.assertRaises(LookupError):
            await c.remove('2')
        async with self.lock:
            with self.assertRaisesRegex(mc.Conflict, 'in progress'):
                await c.remove('1')
        self.assertEqual(await c.use_thread_network(), {'name': 'Home', 'channel': 15})
        self.assertIn(('set_thread_dataset', {'dataset': '0e080000000000010000B'}, 15), matter.calls)
        self.assertEqual((await c.use_thread_network('A'))['name'], 'Other')
        with self.assertRaises(ValueError):
            await c.use_thread_network('missing')
        overview = await c.overview()
        self.assertEqual(overview['server'], {'bluetooth': True, 'thread_set': True, 'wifi_set': True, 'sdk_version': None})
        self.assertEqual([d['id'] for d in overview['devices']], ['1'])
        self.assertEqual(overview['devices'][0]['name'], 'Lamp')
        self.assertEqual(overview['thread_networks'][1], {'id': 'B', 'name': 'Home', 'channel': 15, 'preferred': True})
        self.assertNotIn('0e08', json.dumps(overview))


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_validate_and_confirm(self):
        mc.NAME_POLL_S = 0.01
        matter = FakeMatter()

        async def devices():
            return []
        app = web.Application(); c = mc.install(app, matter, devices, FakeHA(matter), {'running': False}, asyncio.Lock())
        client = TestClient(TestServer(app)); await client.start_server(); self.addAsyncCleanup(client.close)
        response = await client.get('/api/matter/commissioning')
        self.assertEqual(response.status, 200)
        self.assertEqual([d['name'] for d in (await response.json())['devices']], ['Node 1', 'Node 2'])
        for body, status in [({'action': 'start', 'codes': 'nonsense'}, 400), ({'action': 'start', 'codes': QR, 'network_only': 'yes'}, 400),
                             ({'action': 'remove', 'node_id': '1'}, 400), ({'action': 'remove', 'node_id': 'x', 'confirm': True}, 400),
                             ({'action': 'remove', 'node_id': '9', 'confirm': True}, 404), ({'action': 'continue'}, 409),
                             ({'action': 'retry'}, 409), ({'action': 'dance'}, 400), ([], 400)]:
            response = await client.post('/api/matter/commissioning', json=body)
            self.assertEqual(response.status, status, body)
        self.assertNotIn('remove_node', [call[0] for call in matter.calls])
        response = await client.post('/api/matter/commissioning', json={'action': 'start', 'codes': f'{QR}, Kitchen'})
        self.assertEqual(response.status, 200)
        self.assertNotIn(QR, await response.text())
        await finished(c)
        response = await client.post('/api/matter/commissioning', json={'action': 'remove', 'node_id': 1, 'confirm': True})
        self.assertEqual((await response.json())['removed'], {'node_id': '1', 'was_available': True})
        response = await client.post('/api/matter/commissioning', json={'action': 'clear'})
        self.assertIsNone((await response.json())['job'])

        async def offline(*args, **kwargs):
            raise ConnectionRefusedError('Connection refused')
        app = web.Application(); mc.install(app, offline, devices, FakeHA(matter), {}, asyncio.Lock())
        client = TestClient(TestServer(app)); await client.start_server(); self.addAsyncCleanup(client.close)
        response = await client.get('/api/matter/commissioning')
        self.assertEqual(response.status, 502)
        self.assertIn('Matter Server is unavailable', (await response.json())['error'])


if __name__ == '__main__':
    unittest.main()
