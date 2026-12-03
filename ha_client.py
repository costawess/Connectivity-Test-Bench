"""Shared Home Assistant and Supervisor access. The token never leaves this module."""
import asyncio
import itertools
import json
import logging
import os

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType

LOG = logging.getLogger('connectivity.ha')
WEBSOCKET_URL = 'http://supervisor/core/websocket'
CORE_API_URL = 'http://supervisor/core/api'
SUPERVISOR_URL = 'http://supervisor'
MAX_MESSAGE_BYTES = 64*1024*1024


class HAError(RuntimeError):
    """Home Assistant answered and rejected the request."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class HATimeout(HAError):
    """Home Assistant accepted the request but did not answer within the local wait."""


class HAUnavailable(RuntimeError):
    """The request could not be exchanged with Home Assistant. This is never a device result."""


class Subscription:
    def __init__(self, client, command, data, callback):
        self.client, self.command, self.data, self.callback = client, command, data, callback
        self.message_id = None

    async def start(self, timeout):
        self.message_id, future = await self.client._send(
            self.command, self.data, callback=self.callback)
        await self.client._wait(self.message_id, future, timeout)

    async def close(self):
        self.client._subscriptions.discard(self)
        self.client._callbacks.pop(self.message_id, None)
        if self.client.connected:
            try:
                await self.client.notify('unsubscribe_events', subscription=self.message_id)
            except HAUnavailable:
                pass


class HAClient:
    """One lazily opened WebSocket shared by every protocol, with automatic resubscription."""

    def __init__(self, token=None, websocket_url=WEBSOCKET_URL):
        self._token = token if token is not None else os.environ.get('SUPERVISOR_TOKEN')
        self.websocket_url = websocket_url
        self._ids = itertools.count(1)
        self._pending = {}
        self._callbacks = {}
        self._subscriptions = set()
        self._session = self._socket = self._reader = self._restorer = None
        self._connect_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()
        self._closing = False

    @property
    def configured(self):
        return bool(self._token)

    @property
    def connected(self):
        return self._socket is not None and not self._socket.closed

    async def _connect(self):
        async with self._connect_lock:
            if self.connected:
                return
            if not self._token:
                raise HAUnavailable('Home Assistant access requires the app to run under Supervisor.')
            await self._drop_connection()
            session = ClientSession(timeout=ClientTimeout(total=None, sock_connect=10))
            socket = None
            try:
                async with asyncio.timeout(15):
                    socket = await session.ws_connect(
                        self.websocket_url, heartbeat=30, max_msg_size=MAX_MESSAGE_BYTES,
                        headers={'Authorization': f'Bearer {self._token}'})
                    if (await socket.receive_json()).get('type') != 'auth_required':
                        raise HAUnavailable('Unexpected Home Assistant authentication response')
                    await socket.send_json({'type': 'auth', 'access_token': self._token})
                    if (await socket.receive_json()).get('type') != 'auth_ok':
                        raise HAUnavailable('Home Assistant authentication failed')
            except BaseException as error:
                if socket is not None:
                    await socket.close()
                await session.close()
                if isinstance(error, (asyncio.CancelledError, HAUnavailable)):
                    raise
                # The original text can contain connection details, so it is not propagated.
                raise HAUnavailable(
                    'Home Assistant is unreachable (' + type(error).__name__ + ')') from None
            self._session, self._socket = session, socket
            self._reader = asyncio.create_task(self._read(socket))

    async def _drop_connection(self):
        session, self._session, self._socket = self._session, None, None
        if session is not None:
            await session.close()

    async def _read(self, socket):
        try:
            async for message in socket:
                if message.type is WSMsgType.TEXT:
                    self._dispatch(json.loads(message.data))
        except (ClientError, ValueError) as error:
            LOG.warning('ha_stream_error %s', type(error).__name__)
        finally:
            if not socket.closed:
                await socket.close()
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(HAUnavailable('Home Assistant connection closed'))
            self._pending.clear()
            self._callbacks.clear()
            if self._subscriptions and not self._closing and (
                    self._restorer is None or self._restorer.done()):
                self._restorer = asyncio.create_task(self._restore())

    def _dispatch(self, data):
        message_id = data.get('id')
        if data.get('type') == 'event':
            callback = self._callbacks.get(message_id)
            if callback:
                try:
                    callback(data.get('event'))
                except Exception:
                    LOG.exception('ha_event_handler_failed')
        elif data.get('type') == 'result':
            future = self._pending.pop(message_id, None)
            if future and not future.done():
                if data.get('success'):
                    future.set_result(data.get('result'))
                else:
                    error = data.get('error') or {}
                    future.set_exception(HAError(
                        error.get('message') or 'Request rejected', error.get('code')))

    async def _restore(self):
        delay = 1
        while self._subscriptions and not self._closing:
            await asyncio.sleep(delay)
            try:
                await self._connect()
                for subscription in list(self._subscriptions):
                    await subscription.start(15)
                return
            except (HAUnavailable, HAError) as error:
                LOG.warning('ha_resubscribe_failed %s', error)
                delay = min(30, delay*2)

    async def _send(self, command, data, callback=None, expect_result=True):
        await self._connect()
        # IDs must reach Home Assistant in increasing order, so allocate and send together.
        async with self._send_lock:
            if not self.connected:
                raise HAUnavailable('Home Assistant connection closed')
            message_id = next(self._ids)
            future = None
            if expect_result:
                future = asyncio.get_running_loop().create_future()
                self._pending[message_id] = future
            if callback:
                self._callbacks[message_id] = callback
            try:
                await self._socket.send_json({'id': message_id, 'type': command, **data})
            except BaseException as error:
                self._pending.pop(message_id, None)
                self._callbacks.pop(message_id, None)
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise HAUnavailable('Home Assistant connection closed') from None
        return message_id, future

    async def _wait(self, message_id, future, timeout):
        try:
            async with asyncio.timeout(timeout):
                return await future
        except TimeoutError:
            raise HATimeout(f'No response within {timeout:g} s') from None
        finally:
            self._pending.pop(message_id, None)

    async def call(self, command, timeout=15, **data):
        message_id, future = await self._send(command, data)
        return await self._wait(message_id, future, timeout)

    async def notify(self, command, **data):
        """Send a command whose handler never returns a result."""
        await self._send(command, data, expect_result=False)

    async def subscribe(self, command, callback, timeout=15, **data):
        subscription = Subscription(self, command, data, callback)
        try:
            await subscription.start(timeout)
        except BaseException:
            self._callbacks.pop(subscription.message_id, None)
            raise
        self._subscriptions.add(subscription)
        return subscription

    async def snapshot(self, command, timeout=5, **data):
        """Return the first event of a subscription whose first event is the current state."""
        first = asyncio.get_running_loop().create_future()
        subscription = await self.subscribe(
            command, lambda event: None if first.done() else first.set_result(event), timeout, **data)
        try:
            async with asyncio.timeout(timeout):
                return await first
        except TimeoutError:
            return None
        finally:
            await subscription.close()

    async def registries(self):
        """Devices, entities, and area names. Read-only."""
        devices, entities, areas = await asyncio.gather(
            self.call('config/device_registry/list'),
            self.call('config/entity_registry/list'),
            self.call('config/area_registry/list'))
        return devices, entities, {area['area_id']: area['name'] for area in areas}

    async def _get(self, url, timeout):
        if not self._token:
            raise HAUnavailable('Home Assistant access requires the app to run under Supervisor.')
        try:
            async with ClientSession(timeout=ClientTimeout(total=timeout)) as session:
                async with session.get(url, headers={'Authorization': f'Bearer {self._token}'},
                                       allow_redirects=False) as response:
                    body = None
                    if 'json' in response.headers.get('Content-Type', ''):
                        body = await response.json()
                    return response.status, body
        except (ClientError, TimeoutError, ValueError) as error:
            raise HAUnavailable('API is unreachable (' + type(error).__name__ + ')') from None

    async def entity_state(self, entity_id, timeout=10):
        status, body = await self._get(f'{CORE_API_URL}/states/{entity_id}', timeout)
        if status != 200 or not isinstance(body, dict):
            raise HAError(f'Entity {entity_id} is not available (HTTP {status})')
        return body

    async def supervisor(self, path, timeout=30):
        """Read a Supervisor endpoint. A missing role is reported as HAError code 'forbidden'."""
        status, body = await self._get(SUPERVISOR_URL+path, timeout)
        if status in (401, 403):
            raise HAError('The current app role does not allow this Supervisor request.', 'forbidden')
        if status != 200 or not isinstance(body, dict) or body.get('result') != 'ok':
            message = body.get('message') if isinstance(body, dict) else None
            raise HAError(message or f'Supervisor returned HTTP {status}')
        return body.get('data') or {}

    async def close(self):
        self._closing = True
        self._subscriptions.clear()
        for task in (self._restorer, self._reader):
            if task and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await self._drop_connection()
