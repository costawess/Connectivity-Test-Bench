"""Direct browser access tests. They use real local sockets and never contact Home Assistant."""
import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import ClientSession, CookieJar, web

import access_control
from access_control import COOKIE, AccessControl, install
from ha_client import HAUnavailable

PASSWORD = 'correct horse é 1'


class AccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ha = AsyncMock()
        self.ha.call.return_value = {'internal_url': None, 'external_url': 'https://ha.example/'}
        self.calls = []
        self.clients = []
        await self.start(PASSWORD)

    async def start(self, password):
        app = web.Application()

        async def handler(request):
            self.calls.append((request.method, request.path))
            return web.json_response({'ok': True})

        app.router.add_get('/', handler)
        for path in ('/api/status', '/app.js', '/logo.png', '/favicon.png'):
            app.router.add_get(path, handler)
        app.router.add_post('/api/command', handler)
        self.access = install(app, password, self.ha)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        ports = []
        for _ in range(2):
            site = web.TCPSite(self.runner, '127.0.0.1', 0)
            await site.start()
            ports.append(site._server.sockets[0].getsockname()[1])
        self.access.ingress_port = ports[0]
        self.ingress, self.direct = (f'http://127.0.0.1:{port}' for port in ports)
        self.client = self.new_client()

    async def stop(self):
        for client in self.clients:
            await client.close()
        self.clients = []
        await self.runner.cleanup()

    async def asyncTearDown(self):
        await self.stop()

    def new_client(self):
        client = ClientSession(cookie_jar=CookieJar(unsafe=True))
        self.clients.append(client)
        return client

    async def request(self, method, path, *, base=None, client=None, origin=True, headers=None, **options):
        base = base or self.direct
        headers = dict(headers or {})
        if method != 'GET' and origin:
            headers.setdefault('Origin', base if origin is True else origin)
        async with (client or self.client).request(
                method, base+path, headers=headers, allow_redirects=False, **options) as response:
            await response.read()
            return response

    async def login(self, password=PASSWORD, **options):
        return await self.request('POST', '/login', data={'password': password}, **options)

    async def test_ingress_needs_no_app_password_but_accepts_only_the_supervisor(self):
        for method, path in (('GET', '/'), ('GET', '/api/status'), ('POST', '/api/command')):
            response = await self.request(method, path, base=self.ingress, origin=False)
            self.assertEqual(response.status, 200)
        self.assertNotIn('X-Frame-Options', response.headers)
        self.calls.clear()
        self.access.ingress_clients = access_control.INGRESS_CLIENTS-{'127.0.0.1'}
        self.assertIn('172.30.32.2', self.access.ingress_clients)
        for headers in ({}, {'X-Forwarded-For': '172.30.32.2', 'X-Real-IP': '172.30.32.2',
                             'Forwarded': 'for=172.30.32.2', 'X-Remote-User-Id': 'admin'}):
            response = await self.request('GET', '/api/status', base=self.ingress, headers=headers)
            self.assertEqual(response.status, 403)
        self.assertEqual(self.calls, [])

    async def test_direct_requests_need_a_session_even_with_forged_headers(self):
        forged = {'X-Forwarded-For': '172.30.32.2', 'X-Ingress-Path': '/api/hassio_ingress/x',
                  'X-Remote-User-Id': 'admin', 'X-Hass-Source': 'core.ingress',
                  'Host': self.ingress.removeprefix('http://'), 'Cookie': COOKIE+'=forged'}
        for headers in ({}, forged):
            origin = 'http://'+headers['Host'] if 'Host' in headers else True
            for method, path in (('GET', '/api/status'), ('GET', '/app.js'), ('GET', '/api/access'),
                                 ('GET', '/missing'), ('GET', '//api/status'), ('POST', '/api/command')):
                response = await self.request(method, path, origin=origin, headers=headers)
                with self.subTest(path=path, forged=bool(headers)):
                    self.assertEqual(response.status, 401)
                    self.assertIn('X-Login-Required', response.headers)
        response = await self.request('GET', '/')
        self.assertEqual((response.status, response.headers['Location']), (303, 'login'))
        self.assertEqual(self.calls, [])
        self.assertEqual((await self.request('GET', '/logo.png')).status, 200)
        self.assertEqual((await self.request('POST', '/logo.png')).status, 401)

    async def test_login_session_and_logout(self):
        page = await self.request('GET', '/login')
        self.assertEqual(page.status, 200)
        response = await self.login()
        self.assertEqual((response.status, response.headers['Location']), (303, './'))
        cookie = response.headers['Set-Cookie']
        for attribute in ('HttpOnly', 'SameSite=Strict', 'Path=/', 'Max-Age=604800'):
            self.assertIn(attribute, cookie)
        token = response.cookies[COOKIE].value
        self.assertGreaterEqual(len(token), 40)
        self.assertNotIn(token, repr(self.access.sessions))
        self.assertEqual((await self.request('GET', '/api/status')).status, 200)
        self.assertEqual((await self.request('POST', '/api/command')).status, 200)
        self.assertEqual((await self.request('GET', '/login')).status, 303)
        self.assertEqual((await self.request('GET', '/missing')).status, 404)
        self.assertEqual((await self.request('GET', '/logout')).status, 404)
        self.assertEqual((await self.request('GET', '/api/status')).status, 200)
        self.assertEqual((await self.request('POST', '/logout')).headers['Location'], 'login')
        # The old cookie no longer works, even if someone kept a copy.
        response = await self.request('GET', '/api/status', client=self.new_client(),
                                      headers={'Cookie': f'{COOKIE}={token}'})
        self.assertEqual(response.status, 401)

    async def test_other_sites_and_ports_cannot_send_commands(self):
        await self.login()
        self.calls.clear()
        for origin in (False, 'null', 'http://evil.example', self.ingress, 'http://[broken',
                       'file://'+self.direct.removeprefix('http://')):
            with self.subTest(origin=origin):
                response = await self.request('POST', '/api/command', origin=origin)
                self.assertEqual(response.status, 403)
        self.assertEqual((await self.login(origin='http://evil.example')).status, 403)
        self.assertEqual((await self.request('POST', '/logout', origin='http://evil.example')).status, 403)
        self.assertEqual(self.calls, [])
        self.assertEqual((await self.request('GET', '/api/status')).status, 200)

    async def test_password_guesses_are_limited_including_parallel_requests(self):
        results = await asyncio.gather(*(self.login(f'wrong password {i}') for i in range(20)))
        statuses = [response.status for response in results]
        self.assertEqual((statuses.count(403), statuses.count(429)), (5, 15))
        blocked = await self.login()
        self.assertEqual(blocked.status, 429)
        self.assertGreater(int(blocked.headers['Retry-After']), 200)
        self.assertEqual((await self.request('GET', '/api/status')).status, 401)
        # Guessing a password does not affect Home Assistant ingress.
        self.assertEqual((await self.request('GET', '/', base=self.ingress)).status, 200)
        now = access_control.time.monotonic()
        with patch.object(access_control.time, 'monotonic', return_value=now+301):
            self.assertEqual((await self.login()).status, 303)
        self.assertEqual(self.access.failures, {})

    async def test_invalid_login_requests_are_rejected_without_reading_large_bodies(self):
        for options, status in [
                ({'json': {'password': PASSWORD}}, 400), ({'data': {'password': 'x'*5000}}, 400),
                ({'data': {}}, 403), ({'data': {'other': PASSWORD}}, 403),
                ({'data': {'password': ''}}, 403), ({'data': {'password': PASSWORD+' '}}, 403)]:
            with self.subTest(status=status, keys=list(options)):
                self.assertEqual((await self.request('POST', '/login', **options)).status, status)
        self.assertEqual((await self.request('PUT', '/login')).status, 405)

    async def test_expired_sessions_are_rejected_and_memory_is_bounded(self):
        await self.login()
        now = access_control.time.monotonic()
        with patch.object(access_control.time, 'monotonic',
                          return_value=now+access_control.SESSION_SECONDS+1):
            self.assertEqual((await self.request('GET', '/api/status')).status, 401)
        for _ in range(access_control.MAX_SESSIONS+20):
            self.access.create_session()
        self.assertEqual(len(self.access.sessions), access_control.MAX_SESSIONS)
        for i in range(access_control.MAX_TRACKED_CLIENTS+20):
            self.access.record_failure(str(i))
        self.assertEqual(len(self.access.failures), access_control.MAX_TRACKED_CLIENTS)

    async def test_two_character_password_works(self):
        for password in ('24', 'aé'):
            await self.stop()
            await self.start(password)
            with self.subTest(password):
                self.assertEqual((await self.request('GET', '/api/status')).status, 401)
                self.assertEqual((await self.login(password[0])).status, 403)
                self.assertEqual((await self.login(password)).status, 303)
                self.assertEqual((await self.request('GET', '/api/status')).status, 200)

    async def test_direct_access_is_off_without_a_valid_password(self):
        for password in (None, '', 'x', 1234567890, ['x'*10]):
            await self.stop()
            with self.assertLogs('connectivity.access', 'WARNING') as logs:
                await self.start(password)
            self.calls.clear()
            with self.subTest(repr(password)):
                self.assertEqual((await self.request('GET', '/logo.png')).status, 200)
                self.calls.clear()
                for method, path in (('GET', '/'), ('POST', '/logo.png'), ('GET', '/api/status'),
                                     ('POST', '/login'), ('POST', '/api/command')):
                    self.assertEqual((await self.request(method, path)).status, 503)
                self.assertEqual(self.calls, [])
                self.assertEqual((await self.request('GET', '/', base=self.ingress)).status, 200)
                self.assertNotIn('xxxxx', ''.join(logs.output))

    async def test_direct_pages_cannot_be_framed_or_stored(self):
        for path in ('/login', '/api/status', '/missing'):
            headers = (await self.request('GET', path)).headers
            self.assertEqual(headers['X-Frame-Options'], 'DENY')
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertEqual(headers['Referrer-Policy'], 'same-origin')
            self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])

    async def test_home_assistant_address_is_configured_and_never_guessed(self):
        async def info(base):
            async with self.client.get(base+'/api/access') as response:
                return await response.json()
        await self.login()
        self.assertEqual(await info(self.direct),
                         {'mode': 'direct', 'home_assistant_url': 'https://ha.example'})
        self.ha.call.return_value = {'internal_url': 'javascript:alert(1)', 'external_url': None}
        self.assertIsNone((await info(self.direct))['home_assistant_url'])
        self.ha.call.side_effect = HAUnavailable('offline')
        self.assertIsNone((await info(self.direct))['home_assistant_url'])
        self.ha.call.reset_mock()
        self.assertEqual(await info(self.ingress), {'mode': 'ingress', 'home_assistant_url': None})
        self.ha.call.assert_not_awaited()

    def test_unknown_connections_use_the_password_rule(self):
        access = AccessControl(PASSWORD, None)
        for transport in (None, unittest.mock.Mock(get_extra_info=lambda name: None)):
            self.assertTrue(access.is_direct(unittest.mock.Mock(transport=transport)))

    def test_server_uses_the_access_rules_first(self):
        from test_server import server
        self.assertIs(server.app.middlewares[0].__self__, server.access)
        self.assertEqual(server.access.ingress_port, 8099)
        source = Path(server.__file__).read_text(encoding='utf-8')
        self.assertIn('port=8099,sock=direct_socket()', source)
        folder = Path(server.__file__).parent
        docker = (folder/'Dockerfile').read_text(encoding='utf-8')
        for name in ('access_control.py', 'access.js'):
            self.assertIn(' '+name+' ', docker)


if __name__ == '__main__':
    unittest.main()
