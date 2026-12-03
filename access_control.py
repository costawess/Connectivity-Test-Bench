"""Separate access rules for Home Assistant ingress and direct browser connections.

Home Assistant authenticates ingress users, so that port accepts only the Supervisor. Every other
port requires the app password. The local port that accepted the connection selects the rule.
Request headers are never trusted for this decision.
"""
import hashlib
import hmac
import html
import logging
import math
import os
import secrets
import socket
import time
from urllib.parse import urlsplit

from aiohttp import web

from ha_client import HAError, HAUnavailable

LOG = logging.getLogger('connectivity.access')
INGRESS_PORT, DIRECT_PORT = 8099, 8100
# Home Assistant forwards ingress from this address. Loopback is only reachable in the container.
INGRESS_CLIENTS = frozenset({'172.30.32.2', '127.0.0.1', '::1'})
COOKIE = 'connectivity_session'
MINIMUM_PASSWORD = 2
SESSION_SECONDS = 7*24*3600
MAX_SESSIONS = 100
MAX_FAILURES, FAILURE_WINDOW = 5, 300
MAX_TRACKED_CLIENTS = 1000
MAX_LOGIN_BYTES = 4096
PUBLIC_ASSETS = frozenset({'/logo.png', '/favicon.png'})
LOGIN_REQUIRED = 'X-Login-Required'

PAGE = '''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connectivity Test Bench</title><link rel="icon" href="favicon.png">
<style>
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:#111;color:#e1e1e1;font:16px/1.5 Roboto,"Noto Sans",Arial,sans-serif}}
main{{width:min(100%,400px);padding:28px;background:#1c1c1c;border:1px solid #363636;border-radius:12px}}
img{{display:block;border-radius:14px}}h1{{font-size:22px;font-weight:500;margin:16px 0}}
label{{display:block;margin-bottom:6px;color:#b0b0b0}}
input,button{{width:100%;min-height:44px;padding:10px 12px;border-radius:6px;font:inherit}}
input{{background:#282828;color:inherit;border:1px solid #5a5a5a}}
button{{margin-top:16px;background:#183138;color:#00bcd4;border:1px solid #00bcd4;cursor:pointer}}
:focus-visible{{outline:2px solid #00bcd4;outline-offset:2px}}[role=alert]{{color:#ffb74d}}
</style></head><body><main><img src="logo.png" alt="HNL" width="64" height="64">
<h1>Connectivity Test Bench</h1>{content}</main></body></html>'''

FORM = '''{message}<form method="post" action="login"><label for="password">App password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
<button type="submit">Sign in</button></form>'''

DISABLED = f'''<p>Direct browser access is off.</p><p>In Home Assistant, open this app, select
Configuration, set web_password with at least {MINIMUM_PASSWORD} characters, save, and restart the
app.</p>'''


def digest(value):
    return hashlib.sha256(value.encode('utf-8', 'surrogatepass')).digest()


def page(content, status=200, **headers):
    return web.Response(text=PAGE.format(content=content), status=status,
                        content_type='text/html', headers=headers)


def sign_in_page(message='', status=200, **headers):
    alert = f'<p role="alert">{html.escape(message)}</p>' if message else ''
    return page(FORM.format(message=alert), status, **headers)


def same_origin(request):
    """Browsers send Origin with every POST. Cookies alone do not separate ports on one host."""
    try:
        origin = urlsplit(request.headers.get('Origin', ''))
    except ValueError:
        return False
    return origin.scheme in ('http', 'https') and origin.netloc.lower() == request.host.lower()


def direct_socket(port=DIRECT_PORT):
    return socket.create_server(('0.0.0.0', port))


class AccessControl:
    def __init__(self, password, ha, ingress_port=INGRESS_PORT, ingress_clients=INGRESS_CLIENTS):
        self.ha, self.ingress_port, self.ingress_clients = ha, ingress_port, ingress_clients
        valid = isinstance(password, str) and len(password) >= MINIMUM_PASSWORD
        self.password = digest(password) if valid else None
        self.sessions, self.failures = {}, {}
        if not valid:
            LOG.warning('Direct browser access is off. Set web_password with at least %s characters.',
                        MINIMUM_PASSWORD)

    def is_direct(self, request):
        """Anything that did not arrive on the ingress port needs a password."""
        address = request.transport.get_extra_info('sockname') if request.transport else None
        return not address or address[1] != self.ingress_port

    # Sessions and login attempts ------------------------------------------------------------

    def create_session(self):
        now = time.monotonic()
        self.sessions = {key: expiry for key, expiry in self.sessions.items() if expiry > now}
        while len(self.sessions) >= MAX_SESSIONS:
            del self.sessions[min(self.sessions, key=self.sessions.get)]
        token = secrets.token_urlsafe(32)
        # Only a hash is stored, so session memory does not contain usable cookies.
        self.sessions[digest(token)] = now+SESSION_SECONDS
        return token

    def authenticated(self, request):
        token = request.cookies.get(COOKIE)
        return bool(token) and self.sessions.get(digest(token), 0) > time.monotonic()

    def blocked_for(self, client):
        count, started = self.failures.get(client, (0, 0))
        remaining = started+FAILURE_WINDOW-time.monotonic()
        if count and remaining <= 0:
            del self.failures[client]
        return math.ceil(remaining) if count >= MAX_FAILURES and remaining > 0 else 0

    def record_failure(self, client):
        now = time.monotonic()
        count, started = self.failures.get(client, (0, now))
        self.failures[client] = (count+1, started)
        if len(self.failures) > MAX_TRACKED_CLIENTS:
            self.failures = {key: value for key, value in self.failures.items()
                             if value[1]+FAILURE_WINDOW > now}
            while len(self.failures) > MAX_TRACKED_CLIENTS:
                del self.failures[min(self.failures, key=lambda key: self.failures[key][1])]

    async def login(self, request):
        if request.method in ('GET', 'HEAD'):
            if self.authenticated(request):
                raise web.HTTPSeeOther('./')
            return sign_in_page()
        if request.method != 'POST':
            raise web.HTTPMethodNotAllowed(request.method, ['GET', 'POST'])
        if request.content_type != 'application/x-www-form-urlencoded' \
                or request.content_length is None or request.content_length > MAX_LOGIN_BYTES:
            return sign_in_page('Invalid sign-in request.', 400)
        supplied = (await request.post()).get('password')
        client = request.remote or 'unknown'
        # There is no await between this check and the result, so parallel guesses are also limited.
        wait = self.blocked_for(client)
        if wait:
            return sign_in_page(f'Too many attempts. Try again in {math.ceil(wait/60)} min.', 429,
                                **{'Retry-After': str(wait)})
        if not isinstance(supplied, str) or not hmac.compare_digest(digest(supplied), self.password):
            self.record_failure(client)
            LOG.warning('direct_sign_in_failed client=%s', client)
            return sign_in_page('Incorrect password.', 403)
        self.failures.pop(client, None)
        response = web.HTTPSeeOther('./')
        response.set_cookie(COOKIE, self.create_session(), max_age=SESSION_SECONDS, path='/',
                            httponly=True, samesite='Strict', secure=request.secure)
        raise response

    def logout(self, request):
        self.sessions.pop(digest(request.cookies.get(COOKIE, '')), None)
        response = web.HTTPSeeOther('login')
        response.del_cookie(COOKIE, path='/')
        raise response

    # Application integration ------------------------------------------------------------------

    @web.middleware
    async def middleware(self, request, handler):
        if not self.is_direct(request):
            if request.remote not in self.ingress_clients:
                raise web.HTTPForbidden(text='This port accepts only Home Assistant ingress.')
            return await handler(request)
        reading = request.method in ('GET', 'HEAD')
        if reading and request.path in PUBLIC_ASSETS:
            return await handler(request)  # Sign-in and setup pages also show the logo.
        if self.password is None:
            return page(DISABLED, 503)
        if not reading and not same_origin(request):
            return web.json_response({'error': 'This request did not come from this app.'}, status=403)
        if request.path == '/login':
            return await self.login(request)
        if not self.authenticated(request):
            if reading and request.path == '/':
                raise web.HTTPSeeOther('login')
            return web.json_response({'error': 'Your session has ended. Sign in again.'}, status=401,
                                     headers={LOGIN_REQUIRED: 'true'})
        if request.path == '/logout' and request.method == 'POST':
            self.logout(request)
        return await handler(request)

    async def protect_response(self, request, response):
        if not self.is_direct(request):
            return  # Home Assistant must be able to display ingress in a frame.
        response.headers.update({
            'X-Frame-Options': 'DENY', 'Content-Security-Policy': "frame-ancestors 'none'",
            'X-Content-Type-Options': 'nosniff',
            # "no-referrer" would make browsers send "Origin: null" with the sign-in form.
            'Referrer-Policy': 'same-origin'})
        if request.path not in PUBLIC_ASSETS and not request.path.endswith(('.js', '.css')):
            response.headers['Cache-Control'] = 'no-store'

    async def home_assistant_url(self):
        """Return the address configured in Home Assistant. The port or protocol is never guessed."""
        try:
            config = await self.ha.call('get_config', timeout=5)
        except (HAError, HAUnavailable):
            return None
        for key in ('internal_url', 'external_url'):
            url = (config or {}).get(key)
            if isinstance(url, str) and urlsplit(url).scheme in ('http', 'https'):
                return url.rstrip('/')
        return None

    async def info(self, request):
        direct = self.is_direct(request)
        return web.json_response({
            'mode': 'direct' if direct else 'ingress',
            'home_assistant_url': await self.home_assistant_url() if direct else None})


def install(app, password, ha):
    access = AccessControl(password, ha)
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'access.js')

    async def asset(request):
        return web.FileResponse(script)

    app.router.add_get('/access.js', asset)
    app.router.add_get('/api/access', access.info)
    app.middlewares.insert(0, access.middleware)  # Check access before every other middleware.
    app.on_response_prepare.append(access.protect_response)
    return access
