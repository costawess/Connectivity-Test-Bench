"""Connect the protocol workspaces to the existing app without changing its Matter handlers."""
import logging
import os
import sqlite3
from pathlib import Path

from aiohttp import web

from ha_client import HAClient
from protocol_bluetooth import BluetoothDriver
from protocol_core import ProtocolManager, public_definition
from protocol_wifi import WiFiDriver
from protocol_zigbee import ZigbeeDriver

LOG = logging.getLogger('connectivity.protocols')
ASSETS = ('protocols.js', 'protocols.css')
MATTER_REQUESTS = {('POST', '/api/start'), ('POST', '/api/command'), ('POST', '/api/framework/start'),
                   ('GET', '/api/compatibility')}


def channel_band(technology, channel):
    """Return (center, width) in MHz for a 2.4 GHz channel, or None."""
    if type(channel) is not int:
        return None
    if technology == '802.15.4' and 11 <= channel <= 26:
        return 2405+5*(channel-11), 2
    if technology == 'Wi-Fi' and 1 <= channel <= 14:
        return 2484 if channel == 14 else 2407+5*channel, 20
    return {37: (2402, 2), 38: (2426, 2), 39: (2480, 2)}.get(channel) if technology == 'BLE' else None


def coexistence(networks):
    """Compare nominal channel frequencies. This is not a measurement of interference."""
    bands = []
    for label, technology, channel in networks:
        band = channel_band(technology, channel)
        if band:
            center, width = band
            bands.append(dict(label=label, technology=technology, channel=channel, center_mhz=center,
                              low_mhz=center-width/2, high_mhz=center+width/2))
    overlaps = [
        dict(first=f"{a['label']}, channel {a['channel']}", second=f"{b['label']}, channel {b['channel']}",
             overlap_mhz=min(a['high_mhz'], b['high_mhz'])-max(a['low_mhz'], b['low_mhz']))
        for index, a in enumerate(bands) for b in bands[index+1:]
        if a['low_mhz'] < b['high_mhz'] and b['low_mhz'] < a['high_mhz']]
    return dict(bands=bands, overlaps=overlaps)


class ProtocolApp:
    def __init__(self, rpc, matter_devices, shared, command_lock, data_dir, ha=None):
        self.rpc, self.shared, self.command_lock = rpc, shared, command_lock
        self.ha = ha or HAClient()
        self.matter_requests = 0
        root = Path(data_dir)
        self.managers = {}
        for driver in (BluetoothDriver(self.ha), ZigbeeDriver(self.ha),
                       WiFiDriver(self.ha, rpc, matter_devices)):
            name = driver.definition.protocol
            # Separate files keep existing Matter data and configuration unchanged.
            self.managers[name] = ProtocolManager(
                driver, sqlite3.connect(str(root/f'{name}.sqlite')), root/f'config_{name}.json', self.guard)
        for manager in self.managers.values():
            manager.siblings = list(self.managers.values())

    # Matter traffic from Wi-Fi tests and from the Matter workspace must not overlap -----------

    def uses_matter(self, device, config=None):
        if not device['id'].startswith('matter:'):
            return False
        return config is None or self.managers['wifi'].driver.uses_matter(device, config)

    def guard(self, devices, config=None):
        if any(self.uses_matter(device, config) for device in devices) and (
                self.shared.get('running') or self.shared.get('framework_active')
                or self.command_lock.locked() or self.matter_requests):
            raise ValueError('Stop the Matter experiment or wait for its command before reading Matter '
                             'devices from the Wi-Fi workspace.')

    @property
    def reading_matter(self):
        manager = self.managers['wifi']
        if manager.operation_device and self.uses_matter({'id': manager.operation_device}):
            return True
        return manager.active and any(self.uses_matter(device, manager.run['configuration'])
                                      for device in manager.run['devices'])

    @web.middleware
    async def matter_exclusivity(self, request, handler):
        affected = (request.method, request.path) in MATTER_REQUESTS or (
            request.method == 'GET' and request.path == '/api/commands'
            and request.query.get('live') == '1')
        if not affected:
            return await handler(request)
        if self.reading_matter:
            return web.json_response({'error': 'Stop the Wi-Fi experiment or operation that is reading '
                                               'Matter devices first.'}, status=409)
        self.matter_requests += 1
        try:
            return await handler(request)
        finally:
            self.matter_requests -= 1

    # Views -------------------------------------------------------------------------------

    def states(self):
        result = {name: manager.run['state'] if manager.active else 'Idle'
                  for name, manager in self.managers.items()}
        result['matter'] = 'Running' if self.shared.get('running') \
            or self.shared.get('framework_active') else 'Idle'
        return result

    async def overview(self):
        networks = [('BLE advertising', 'BLE', channel) for channel in (37, 38, 39)]
        zigbee, wifi = self.managers['zigbee'], self.managers['wifi']
        networks += [(label, '802.15.4', channel)
                     for label, channel in await zigbee.driver.channels(zigbee.config.config)]
        try:
            threads = {value for node in await self.rpc('get_nodes')
                       for path, value in node.get('attributes', {}).items()
                       if path.split('/')[1:] == ['53', '0'] and type(value) is int}
        except Exception:
            threads = set()  # The Matter Server is optional for this overview.
        networks += [('Thread', '802.15.4', channel) for channel in sorted(threads)]
        networks += [(label, 'Wi-Fi', channel) for label, channel in await wifi.driver.channels()]
        return dict(
            **coexistence(networks),
            note='Nominal channel overlap from currently known channels. It does not measure '
                 'interference, traffic, or signal level. Wi-Fi channels are shown with a nominal '
                 'width of 20 MHz and come from Matter devices or the last access point scan. '
                 'Other networks can exist. BLE connections use 37 other channels and can avoid busy ones.')

    async def handle(self, request):
        name, operation = request.match_info['protocol'], request.match_info['operation']
        try:
            if request.method == 'GET' and name == 'all':
                if operation == 'states':
                    return web.json_response(self.states())
                if operation == 'overview':
                    return web.json_response(await self.overview())
            manager = self.managers.get(name)
            if manager is None:
                return web.json_response({'error': 'Unknown protocol'}, status=404)
            if request.method == 'GET':
                return await self.read(manager, operation, request.query)
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError('The request must be a JSON object')
            return web.json_response(await self.write(manager, operation, body))
        except (ValueError, KeyError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400)
        except Exception as error:
            LOG.warning('protocol_request_failed %s %s: %s', name, operation, type(error).__name__)
            return web.json_response({'error': str(error) or type(error).__name__}, status=502)

    @staticmethod
    def configuration(manager):
        return {**manager.config.document, 'recovery_notice': manager.config.error,
                'definition': public_definition(manager.definition)}

    async def read(self, manager, operation, query):
        config = manager.config.config
        if operation == 'config':
            result = self.configuration(manager)
        elif operation == 'status':
            result = manager.snapshot()
        elif operation == 'history':
            result = manager.storage.runs()
        elif operation == 'devices':
            devices = await manager.driver.discover(config)
            result = dict(devices=devices, capabilities={
                device['id']: {key: dict(status=item['status'], reason=item['reason'])
                               for key, item in manager.driver.report(device, config).items()}
                for device in devices if device['id'] in config['device_ids']})
        elif operation == 'environment':
            result = await manager.driver.environment(config)
        elif operation == 'catalog':
            result = await manager.catalog(query.get('id', ''), query.get('live') == '1')
        elif operation == 'export':
            run_id, kind = query.get('id', ''), query.get('format', 'json')
            data, mime = manager.export(run_id, kind)
            return web.Response(body=data, content_type=mime, headers={
                'Content-Disposition': f'attachment; filename="{manager.protocol}-{run_id}.{kind}"'})
        else:
            raise ValueError('Unknown operation')
        return web.json_response(result)

    async def write(self, manager, operation, body):
        if operation == 'config':
            manager.config.update(body)
            return self.configuration(manager)
        if operation == 'start':
            return await manager.start(body.get('config', manager.config.config))
        if operation == 'execute':
            return await manager.execute_operation(body)
        if operation == 'stop':
            await manager.stop()
        elif operation == 'pause':
            manager.pause()
        elif operation == 'resume':
            manager.resume()
        elif operation == 'reset':
            if manager.active:
                raise ValueError('Stop the experiment before clearing the live view')
            manager.clear()
        elif operation == 'event':
            manager.add_event(body.get('text'))
        elif operation == 'conditions':
            manager.set_conditions(body.get('conditions'))
        elif operation == 'load':
            manager.load(body['id'])
        elif operation == 'delete':
            manager.delete(body['id'])
        else:
            raise ValueError('Unknown operation')
        return {'ok': True}

    async def startup(self, app):
        for manager in self.managers.values():
            await manager.startup(app)

    async def cleanup(self, app):
        for manager in self.managers.values():
            await manager.shutdown(app)
        await self.ha.close()


async def revalidate(request, response):
    """Make browsers check for new files, so an update never mixes two interface versions."""
    response.headers.setdefault('Cache-Control', 'no-cache')


def install(app, rpc, matter_devices, shared, command_lock, data_dir=None, ha=None):
    """Add the Bluetooth, Zigbee, and Wi-Fi workspaces to the aiohttp application."""
    if data_dir is None:
        data_dir = '/data' if os.path.isdir('/data') else '.'
    protocols = ProtocolApp(rpc, matter_devices, shared, command_lock, data_dir, ha)
    folder = os.path.dirname(os.path.abspath(__file__))

    async def asset(request):
        return web.FileResponse(os.path.join(folder, request.path.rsplit('/', 1)[-1]))

    for filename in ASSETS:
        app.router.add_get('/'+filename, asset)
    app.router.add_get('/api/protocol/{protocol}/{operation}', protocols.handle)
    app.router.add_post('/api/protocol/{protocol}/{operation}', protocols.handle)
    app.middlewares.append(protocols.matter_exclusivity)
    app.on_response_prepare.append(revalidate)
    app.on_startup.append(protocols.startup)
    app.on_cleanup.append(protocols.cleanup)
    return protocols
