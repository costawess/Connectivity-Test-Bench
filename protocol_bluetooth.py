"""Bluetooth and BLE: passive reports through Home Assistant or BlueZ, and optional GATT probes.

Home Assistant forwards an advertisement only when its content changes. Those reports give
valid RSSI and scanner information, but cannot give advertising rate, interval, or loss.
"""
import asyncio
import os
import re
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from ha_client import HAError, HAUnavailable
from protocol_core import (ACTIVE, Definition, Driver, InfrastructureError, Observation, metric,
                           number, numeric, request_metrics, setting)

ADDRESS = re.compile(r'^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$')
BASE_UUID = '-0000-1000-8000-00805f9b34fb'
MAX_INVENTORY = 1000
IDLE_SECONDS = 180
DBUS_SOCKET = '/run/dbus/system_bus_socket'
# BlueZ errors about the local adapter. They say nothing about the remote device.
ADAPTER_ERRORS = ('InProgress', 'NotReady', 'not powered', 'No Bluetooth adapters', 'No powered',
                  'AccessDenied', 'ServiceUnknown', 'Not Powered', 'NameHasNoOwner')


def normalize_uuid(value):
    """Expand a 16/32-bit UUID. An empty value means that no characteristic was selected."""
    value = str(value or '').strip().lower().removeprefix('0x')
    if not value:
        return ''
    if re.fullmatch(r'[0-9a-f]{4}', value):
        return '0000'+value+BASE_UUID
    if re.fullmatch(r'[0-9a-f]{8}', value):
        return value+BASE_UUID
    if re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value):
        return value
    raise ValueError('Enter a 16-bit, 32-bit, or 128-bit Bluetooth UUID')


def adapter_name(value):
    if value and not re.fullmatch(r'hci\d{1,2}', value):
        raise ValueError('Bluetooth adapter must be a name such as hci0')
    return value


def valid_rssi(value):
    value = number(value)
    # 127 and -127 mean "not available" in the Bluetooth stacks, not a signal level.
    return value if value is not None and -127 < value <= 20 else None


def metrics():
    result = {}

    def add(key, label, unit, group, text, kind='measured', **options):
        result.update(metric(key, label, unit, group, text, kind, **options))

    radio = ('Received by a Bluetooth scanner from this device. Each scanner or proxy is a separate link. '
             'A value appears only when a new report arrived in this sampling interval; otherwise the '
             'chart shows a gap instead of repeating an old value.')
    add('last_rssi', 'Last RSSI', 'dBm', 'radio', radio, link='last_rssi')
    add('average_rssi', 'Mean RSSI in the sampling interval', 'dBm', 'radio', radio, 'derived',
        link='average_rssi')
    add('tx_power', 'Advertised TX power', 'dBm', 'radio',
        'Reported by the device in its advertisement. Many devices do not include it.', plot=True)
    add('path_loss', 'Estimated path loss', 'dB', 'radio',
        'Advertised TX power minus the last RSSI. Antenna gain and TX power calibration are not '
        'included, and this value is not converted to a distance.', 'derived', plot=True)
    add('scanner', 'Reporting scanner', '', 'radio',
        'Adapter or proxy that supplied the latest report. Home Assistant chooses one scanner per device.')
    add('scanner_changes', 'Scanner changes', 'changes', 'radio',
        'Number of times the reporting scanner changed between reports.', stat=('sum', 'scanner_switches'))

    add('reports', 'Reports in the sampling interval', 'reports', 'reception',
        'Advertisement reports delivered to this app. With Home Assistant, identical advertisements '
        'are suppressed, so this is not a packet count. BlueZ can also combine reports.', plot=True)
    add('reports_total', 'Total reports', 'reports', 'reception',
        'Sum of delivered reports. It is not the number of packets transmitted by the device.',
        stat=('sum', 'reports'))
    lower = ('Available with the local BlueZ source only. It is based on reports delivered by BlueZ, so '
             'the true advertising rate can be higher and the true interval shorter.')
    add('report_rate', 'Report rate (lower bound)', 'reports/s', 'reception', lower, 'derived', plot=True)
    add('mean_report_rate', 'Mean report rate (lower bound)', 'reports/s', 'reception', lower,
        stat=('mean', 'report_rate'))
    add('report_interval', 'Mean interval between reports', 'ms', 'reception', lower, 'derived', plot=True)
    add('report_gap', 'Longest gap between reports', 'ms', 'reception', lower,
        stat=('maximum', 'report_gap_sample'))
    add('last_seen_age', 'Time since the last report', 's', 'reception',
        'Age of the latest report. With Home Assistant, a device that repeats identical '
        'advertisements can be nearby while this value increases.', 'derived', plot=True)
    add('present', 'Present', '', 'reception',
        'With Home Assistant: the device is in its Bluetooth tracker. With BlueZ: a report arrived '
        'within the presence timeout.', 'derived')
    add('presence_rate', 'Presence rate', '%', 'reception',
        'Percentage of samples classified as present. It is not a packet delivery ratio.',
        stat=('percent', 'present'))

    gatt = ('Measured through the local Bluetooth adapter with BlueZ. Bluetooth proxies cannot be used '
            'by external apps. Connecting can interfere with the device and other connections.')
    add('gatt_connect', 'Connection and service discovery', 'ms', 'gatt',
        gatt+' BlueZ completes the connection only after service discovery, so the two stages cannot '
        'be separated.', plot=True)
    add('mean_gatt_connect', 'Mean connection and service discovery', 'ms', 'gatt', gatt,
        stat=('mean', 'gatt_connect'))
    add('gatt_scan', 'Time to find the device', 'ms', 'gatt',
        gatt+' Measured when a scan is needed before connecting. Excluded from the connection time.',
        plot=True)
    add('gatt_read', 'GATT read duration', 'ms', 'gatt',
        gatt+' Duration of one characteristic read on an open connection. It depends on the connection '
        'interval.', plot=True)
    add('gatt_mtu', 'Reported ATT MTU', 'bytes', 'gatt',
        gatt+' Derived from the maximum write size reported by BlueZ. The value 23 can be the default '
        'when BlueZ reports no negotiated value.')
    add('gatt_services', 'Discovered services', 'services', 'gatt', gatt)
    add('gatt_disconnects', 'Unexpected disconnections', 'disconnections', 'gatt',
        gatt+' Disconnections that were not requested by this app.', stat=('sum', 'gatt_drops'))

    external = 'requires_external_instrumentation'
    for key, label, unit, group, reason in [
            ('adv_pdr', 'Advertisement delivery ratio', '%', 'reception',
             'Requires the number of packets transmitted by the device and a packet sniffer. Software '
             'reports are filtered and cannot be used.'),
            ('channel_rssi', 'RSSI on channels 37, 38, and 39', 'dBm', 'radio',
             'Requires a sniffer that identifies the advertising channel.'),
            ('snr', 'Signal-to-noise ratio', 'dB', 'radio',
             'Requires simultaneous signal and noise measurements at the same receiver.'),
            ('connection_rssi', 'RSSI during a connection', 'dBm', 'gatt',
             'Requires HCI access on the host network. This app does not use host networking because '
             'that would expose its port without Home Assistant authentication.'),
            ('connection_interval', 'Connection interval and PHY', '', 'gatt',
             'Requires HCI event capture. BlueZ does not report these values through D-Bus.'),
            ('l2cap_rtt', 'Bluetooth Classic L2CAP echo RTT', 'ms', 'gatt',
             'Requires Bluetooth sockets on the host network, which this app does not use.'),
            ('gatt_throughput', 'GATT throughput', 'kbit/s', 'gatt',
             'Requires a test service in the device firmware.')]:
        add(key, label, unit, group, reason, unavailable=(external, reason))
    result.update(request_metrics('GATT probes'))
    return result


METRICS = metrics()
PASSIVE = ['last_rssi', 'average_rssi', 'tx_power', 'path_loss', 'scanner', 'scanner_changes', 'reports',
           'reports_total', 'last_seen_age', 'present', 'presence_rate', 'actual_interval']
GATT = ['gatt_connect', 'mean_gatt_connect', 'gatt_scan', 'gatt_read', 'gatt_mtu', 'gatt_services',
        'gatt_disconnects']
REQUESTS = ['requests', 'successful', 'failed', 'success_rate', 'timeout_rate', 'availability',
            'read_duration', 'mean_latency', 'p95']
RATE = ['report_rate', 'mean_report_rate', 'report_interval', 'report_gap']

DEFINITION = Definition(
    'bluetooth', 'Bluetooth / BLE',
    {'radio': 'Radio Performance', 'reception': 'Advertisement Reception',
     'gatt': 'GATT Connection Performance', 'reliability': 'Communication Reliability',
     'timing': 'Timing Performance'},
    METRICS, PASSIVE,
    {'Custom Experiment': {},
     'BLE Range Test': {'metrics': PASSIVE},
     'Local Adapter Reception Test': {'passive_source': 'bluez', 'metrics': PASSIVE+RATE},
     'GATT Connection Test': {'gatt_mode': 'connect', 'interval': 10.0, 'timeout': 20.0,
                              'metrics': PASSIVE+GATT+REQUESTS},
     'GATT Read Latency Test': {'gatt_mode': 'read', 'characteristic': '2a00', 'timeout': 20.0,
                                'metrics': GATT+REQUESTS+['jitter', 'p90', 'p99']},
     'Bluetooth Classic Presence Test': {'passive_source': 'bluez', 'transport': 'bredr',
                                         'presence_timeout': 60, 'metrics': PASSIVE},
     'Full Characterization': {'metrics': list(METRICS)}},
    settings={
        'passive_source': setting(
            'acquisition', 'Passive source',
            'Home Assistant uses every adapter and Bluetooth proxy, but suppresses identical '
            'advertisements. BlueZ uses only the local adapter, scans actively, and requests duplicate '
            'reports. Use BlueZ for report rate and interval.', 'choice', 'ha',
            options=[('ha', 'Home Assistant adapters and proxies'), ('bluez', 'Local adapter (BlueZ)'),
                     ('none', 'No passive acquisition')]),
        'transport': setting(
            'acquisition', 'BlueZ transport',
            'Used only with the BlueZ source. Bluetooth Classic devices appear only while discoverable. '
            'The Home Assistant source supports BLE only.', 'choice', 'le',
            options=[('le', 'Bluetooth Low Energy'), ('bredr', 'Bluetooth Classic (BR/EDR)'),
                     ('auto', 'Both')]),
        'adapter': setting('acquisition', 'Local adapter (optional)',
                           'For example hci0. Leave blank for the default adapter. Used by BlueZ and GATT.',
                           'text', '', maximum=10, validator=adapter_name),
        'presence_timeout': numeric('acquisition', 'Presence timeout (s)',
                                    'With BlueZ, classify a device as absent after this time without a '
                                    'report.', 30, 1, 3600),
        'gatt_mode': setting(
            'acquisition', 'GATT probe',
            'Off by default. Connection test opens and closes a connection for each sample. Read '
            'latency keeps one connection open and reads a characteristic for each sample. A connected '
            'device often stops advertising.', 'choice', 'off',
            options=[('off', 'Off'), ('connect', 'Connection test'), ('read', 'Read latency')]),
        'characteristic': setting(
            'acquisition', 'Characteristic to read',
            'Readable characteristic UUID, for example 2a00 (Device Name). Required for Read latency '
            'and optional for the connection test. Some characteristics require pairing.', 'text', '',
            maximum=40, validator=normalize_uuid)},
    conditions=[('scanner_type', 'Scanner or proxy model', 'text'),
                ('advertising_interval_ms', 'Configured advertising interval (ms, if known)', 'number')],
    introduction='Passive BLE reports from Home Assistant adapters and proxies or a local adapter, '
                 'Bluetooth Classic presence, and optional GATT probes.')


class ReportStore:
    """Latest report per address, plus bounded sampling windows for selected addresses."""

    def __init__(self):
        self.devices, self.windows = {}, {}

    def track(self, addresses):
        self.windows = {address: deque(maxlen=20000) for address in addresses}

    def clear_windows(self):
        for window in self.windows.values():
            window.clear()

    def record(self, report, fresh=True):
        address = report['address']
        previous = self.devices.get(address)
        if previous and report['time'] < previous['time']:
            return
        duplicate = previous is not None and report['time'] == previous['time'] \
            and report['source'] == previous['source']
        merged = {**(previous or {}), **{key: value for key, value in report.items() if value is not None}}
        merged.update(present=True, rssi=report['rssi'], tx_power=report['tx_power'])
        self.devices[address] = merged
        if fresh and not duplicate and address in self.windows:
            self.windows[address].append(report)
        if len(self.devices) > MAX_INVENTORY:
            candidates = [a for a in self.devices if a not in self.windows and a != address]
            if candidates:
                del self.devices[min(candidates, key=lambda a: self.devices[a]['time'])]

    def remove(self, address):
        if address in self.windows and address in self.devices:
            self.devices[address]['present'] = False
        elif address not in self.windows:
            self.devices.pop(address, None)

    def take(self, address):
        window = self.windows.get(address)
        if not window:
            return []
        reports = list(window)
        window.clear()
        return reports


class HomeAssistantMonitor:
    """Subscribe on demand and stop when neither a run nor the interface needs the stream."""

    def __init__(self, ha):
        self.ha, self.store = ha, ReportStore()
        self.scanners, self.modes, self.allocations = {}, {}, {}
        self.subscriptions, self.held, self.last_used, self.started = [], False, 0.0, 0.0
        self.lock, self.closing = asyncio.Lock(), None

    def on_advertisement(self, event):
        for item in event.get('remove', []):
            self.store.remove(str(item.get('address', '')).upper())
        for item in event.get('add', []):
            reported = number(item.get('time')) or time.time()
            self.store.record(dict(
                address=str(item['address']).upper(), name=item.get('name'),
                rssi=valid_rssi(item.get('rssi')), tx_power=valid_rssi(item.get('tx_power')),
                source=str(item.get('source') or 'unknown'), connectable=item.get('connectable'),
                service_uuids=item.get('service_uuids') or [],
                manufacturer_ids=sorted(item.get('manufacturer_data') or {}), time=reported),
                # The first event replays Home Assistant history. It is inventory, not a measurement.
                fresh=reported >= self.started)
        if not self.held and time.monotonic()-self.last_used > IDLE_SECONDS and (
                self.closing is None or self.closing.done()):
            self.closing = asyncio.create_task(self.stop())

    def on_scanner(self, event):
        for item in event.get('remove', []):
            self.scanners.pop(item.get('source'), None)
        for item in event.get('add', []):
            self.scanners[item.get('source')] = item

    def on_mode(self, event):
        self.modes[event.get('source')] = event

    def on_allocation(self, event):
        for item in event if isinstance(event, list) else []:
            self.allocations[item.get('source')] = item

    async def ensure(self):
        self.last_used = time.monotonic()
        async with self.lock:
            if self.subscriptions:
                return
            self.started = time.time()
            self.store.devices.clear()
            opened = []
            try:
                opened.append(await self.ha.subscribe(
                    'bluetooth/subscribe_advertisements', self.on_advertisement))
                for command, callback in [
                        ('bluetooth/subscribe_scanner_details', self.on_scanner),
                        ('bluetooth/subscribe_scanner_state', self.on_mode),
                        ('bluetooth/subscribe_connection_allocations', self.on_allocation)]:
                    try:
                        opened.append(await self.ha.subscribe(command, callback))
                    except HAError:
                        continue  # Older Home Assistant versions do not have every status stream.
            except BaseException:
                for subscription in opened:
                    await subscription.close()
                raise
            self.subscriptions = opened

    async def stop(self):
        async with self.lock:
            opened, self.subscriptions = self.subscriptions, []
            for subscription in opened:
                await subscription.close()

    def scanner_name(self, source):
        return (self.scanners.get(source) or {}).get('name') or source


class BlueZ:
    """Local adapter access through the host D-Bus. No HCI socket or host network is used."""

    def __init__(self):
        self.store, self.handles = ReportStore(), {}
        self.scanner, self.lock = None, asyncio.Lock()

    @staticmethod
    def status():
        if sys.platform != 'linux':
            return 'unsupported', 'BlueZ is available only on Linux.'
        if not os.environ.get('DBUS_SYSTEM_BUS_ADDRESS') and not os.path.exists(DBUS_SOCKET):
            return ('requires_additional_permissions',
                    'The host D-Bus is not mounted. Set host_dbus: true in config.yaml and rebuild the app.')
        try:
            import bleak  # noqa: F401
        except ImportError:
            return 'unsupported', 'The bleak package is missing. Rebuild the app.'
        return 'supported', 'Local Bluetooth adapter through BlueZ D-Bus'

    def require(self):
        status, reason = self.status()
        if status != 'supported':
            raise ValueError(reason)

    @staticmethod
    def options(adapter):
        return {'adapter': adapter} if adapter else {}

    def on_detection(self, device, advertisement):
        address = device.address.upper()
        self.handles[address] = device
        if len(self.handles) > MAX_INVENTORY:
            self.handles = {a: d for a, d in self.handles.items() if a in self.store.devices}
        self.store.record(dict(
            address=address, name=advertisement.local_name or device.name,
            rssi=valid_rssi(advertisement.rssi), tx_power=valid_rssi(advertisement.tx_power),
            source=self.source, connectable=None, service_uuids=list(advertisement.service_uuids),
            manufacturer_ids=sorted(str(i) for i in advertisement.manufacturer_data), time=time.time()))

    async def start(self, adapter, transport):
        from bleak import BleakScanner
        async with self.lock:
            if self.scanner:
                return
            self.source = 'BlueZ '+(adapter or 'default adapter')
            # bleak disables duplicate reports by default, which would hide most advertisements.
            scanner = BleakScanner(self.on_detection, scanning_mode='active', bluez={
                **self.options(adapter),
                'filters': {'Transport': transport, 'DuplicateData': True}})
            try:
                async with asyncio.timeout(15):
                    await scanner.start()
            except TimeoutError:
                raise InfrastructureError('The local Bluetooth adapter did not start scanning') from None
            except Exception as error:
                raise InfrastructureError('The local Bluetooth scan failed: '+str(error)) from None
            self.scanner = scanner

    async def stop(self):
        async with self.lock:
            scanner, self.scanner = self.scanner, None
            if scanner:
                await scanner.stop()

    async def find(self, address, timeout, adapter):
        """Return (device, scan milliseconds). A known device needs no extra scan."""
        if self.scanner and address in self.handles:
            return self.handles[address], None
        started = time.monotonic()
        if self.scanner:
            while time.monotonic()-started < timeout:
                if address in self.handles:
                    return self.handles[address], (time.monotonic()-started)*1000
                await asyncio.sleep(.1)
            return None, None
        from bleak import BleakScanner
        device = await BleakScanner.find_device_by_address(
            address, timeout=timeout, bluez=self.options(adapter))
        return device, (time.monotonic()-started)*1000

    @staticmethod
    def classify(error):
        if any(text in str(error) for text in ADAPTER_ERRORS):
            return InfrastructureError('Local Bluetooth adapter error: '+str(error))
        return error

    async def connect(self, address, timeout, adapter, on_disconnect=None):
        """Return (client, scan milliseconds, connection milliseconds)."""
        from bleak import BleakClient
        deadline = time.monotonic()+timeout
        try:
            device, scan_ms = await self.find(address, timeout, adapter)
            if device is None:
                raise RuntimeError(f'Device was not found by the local adapter within {timeout:g} s '
                                   '(scan timeout)')
            remaining = max(.5, deadline-time.monotonic())
            client = BleakClient(device, disconnected_callback=on_disconnect, timeout=remaining,
                                 bluez=self.options(adapter))
            started = time.monotonic()
            try:
                async with asyncio.timeout(remaining):
                    await client.connect()
            except BaseException:
                await self.disconnect(client)
                raise
            return client, scan_ms, (time.monotonic()-started)*1000
        except (TimeoutError, asyncio.CancelledError, InfrastructureError):
            raise
        except Exception as error:
            raise self.classify(error) from None

    @staticmethod
    async def disconnect(client):
        try:
            async with asyncio.timeout(10):
                await client.disconnect()
        except Exception:
            pass  # The connection is already gone or BlueZ will close it when the D-Bus client exits.


def describe_services(client):
    return [dict(uuid=service.uuid, name=service.description, characteristics=[
        dict(uuid=item.uuid, handle=item.handle, name=item.description, properties=list(item.properties))
        for item in service.characteristics]) for service in client.services]


def att_mtu(client):
    sizes = [item.max_write_without_response_size for service in client.services
             for item in service.characteristics]
    return max(sizes)+3 if sizes else None


class BluetoothDriver(Driver):
    definition = DEFINITION

    def __init__(self, ha):
        self.ha, self.monitor, self.bluez = ha, HomeAssistantMonitor(ha), BlueZ()
        self.gatt_lock = asyncio.Lock()
        self.connections, self.drops, self.catalogs = {}, {}, {}
        self.last_sources, self.last_reports, self.window_started = {}, {}, {}
        self.closing_clients = set()

    def store_for(self, config):
        return {'ha': self.monitor.store, 'bluez': self.bluez.store}.get(config['passive_source'])

    async def discover(self, config):
        source = config['passive_source']
        reports, errors = {}, []
        try:
            await self.monitor.ensure()
            for _ in range(30):
                if self.monitor.store.devices:
                    break
                await asyncio.sleep(.1)
            reports.update(self.monitor.store.devices)
        except (HAError, HAUnavailable) as error:
            errors.append('Home Assistant Bluetooth: '+str(error))
        if source == 'bluez' and self.bluez.status()[0] == 'supported':
            try:
                if not self.bluez.scanner:
                    await self.bluez.start(config['adapter'], config['transport'])
                    try:
                        await asyncio.sleep(6)
                    finally:
                        await self.bluez.stop()
                reports.update(self.bluez.store.devices)
            except InfrastructureError as error:
                errors.append(str(error))
        registry, areas = {}, {}
        try:
            devices, _, areas = await self.ha.registries()
            for device in devices:
                for kind, value in device.get('connections', []):
                    if kind == 'bluetooth':
                        registry[str(value).upper()] = device
        except (HAError, HAUnavailable):
            pass
        if not reports and not registry and errors:
            raise RuntimeError(' | '.join(errors))
        selected = {address for address in config['device_ids'] if ADDRESS.match(address)}
        result = []
        for address in reports.keys() | registry.keys() | selected:
            report, known = reports.get(address, {}), registry.get(address, {})
            scanner = self.monitor.scanner_name(report['source']) if report else None
            result.append(dict(
                id=address, name=known.get('name_by_user') or known.get('name') or report.get('name')
                or address, area=areas.get(known.get('area_id')), manufacturer=known.get('manufacturer'),
                model=known.get('model'), ha_device_id=known.get('id'), available=bool(report),
                address=address, rssi=report.get('rssi'), connectable=report.get('connectable'),
                manufacturer_ids=report.get('manufacturer_ids', []),
                summary=' | '.join(filter(None, [
                    address, f"{report['rssi']:g} dBm" if report.get('rssi') is not None else None,
                    scanner, None if report else 'Not currently seen',
                    'Not connectable' if report.get('connectable') is False else None]))))
        # Named Home Assistant devices first, then the strongest signal.
        result.sort(key=lambda d: (d['ha_device_id'] is None, -(d['rssi'] if d['rssi'] is not None
                                                               else -999), d['id']))
        return [d for i, d in enumerate(result) if i < 300 or d['id'] in selected]

    async def prepare(self, devices, config):
        source, mode = config['passive_source'], config['gatt_mode']
        if source == 'none' and mode == 'off':
            raise ValueError('Enable a passive source or a GATT probe')
        if mode == 'read' and not config['characteristic']:
            raise ValueError('Read latency requires a characteristic UUID')
        if source == 'ha' and config['transport'] == 'bredr':
            raise ValueError('Bluetooth Classic requires the local BlueZ source')
        if mode != 'off' or source == 'bluez':
            self.bluez.require()
        addresses = [device['id'] for device in devices]
        self.last_sources, self.last_reports, self.drops = {}, {}, {a: 0 for a in addresses}
        if source == 'ha':
            self.monitor.held = True
            await self.monitor.ensure()
        elif source == 'bluez':
            await self.bluez.start(config['adapter'], config['transport'])
        store = self.store_for(config)
        if store:
            store.track(addresses)
        self.window_started = {address: time.monotonic() for address in addresses}

    def resumed(self):
        self.last_reports.clear()
        for store in (self.monitor.store, self.bluez.store):
            store.clear_windows()
        self.window_started = {address: time.monotonic() for address in self.window_started}

    async def release(self):
        self.monitor.held = False
        self.monitor.last_used = time.monotonic()
        self.monitor.store.track([])
        clients, self.connections = list(self.connections.values()), {}
        for client in clients:
            self.closing_clients.add(id(client))
            await self.bluez.disconnect(client)
        self.closing_clients.clear()
        await self.bluez.stop()
        self.bluez.store.track([])

    async def close(self):
        await self.release()
        await self.monitor.stop()

    def observe_reports(self, address, config, observation):
        store = self.store_for(config)
        if store is None:
            return
        bluez, now = config['passive_source'] == 'bluez', time.time()
        reports = store.take(address)
        window = time.monotonic()-self.window_started.get(address, time.monotonic())
        self.window_started[address] = time.monotonic()
        values, latest = observation.values, store.devices.get(address)
        by_source, switches = {}, 0
        for report in reports:
            previous = self.last_sources.get(address)
            switches += previous is not None and previous != report['source']
            self.last_sources[address] = report['source']
            by_source.setdefault(report['source'], []).append(report)
        values.update(reports=len(reports), scanner_switches=switches)
        for source, items in by_source.items():
            levels = [item['rssi'] for item in items if item['rssi'] is not None]
            observation.links.append(dict(
                neighbor=self.monitor.scanner_name(source), source_id=source,
                last_rssi=items[-1]['rssi'],
                average_rssi=sum(levels)/len(levels) if levels else None,
                reports=len(items), age_s=max(0, now-items[-1]['time'])))
        if reports:
            last = reports[-1]
            values['scanner'] = self.monitor.scanner_name(last['source'])
            if last['tx_power'] is not None:
                values['tx_power'] = last['tx_power']
                if last['rssi'] is not None:
                    values['path_loss'] = last['tx_power']-last['rssi']
            observation.source_timestamp = datetime.fromtimestamp(
                last['time'], timezone.utc).isoformat()
        observation.freshness = 'fresh' if reports else 'no_new_report'
        seen_age = max(0, now-latest['time']) if latest else None
        if seen_age is not None:
            values['last_seen_age'] = seen_age
        if bluez:
            values['present'] = seen_age is not None and seen_age <= config['presence_timeout']
            if window > 0:
                values['report_rate'] = len(reports)/window
            times = [self.last_reports[address]] if address in self.last_reports else []
            times += [report['time'] for report in reports]
            gaps = [(b-a)*1000 for a, b in zip(times, times[1:])]
            if gaps:
                values.update(report_interval=sum(gaps)/len(gaps), report_gap_sample=max(gaps))
            if reports:
                self.last_reports[address] = reports[-1]['time']
        else:
            values['present'] = bool(latest and latest['present'])

    async def open_connection(self, address, config, values):
        def disconnected(client):
            if id(client) not in self.closing_clients:
                self.drops[address] = self.drops.get(address, 0)+1

        client, scan_ms, connect_ms = await self.bluez.connect(
            address, config['timeout'], config['adapter'], disconnected)
        values['gatt_connect'] = connect_ms
        if scan_ms is not None:
            values['gatt_scan'] = scan_ms
        values['gatt_services'] = len(list(client.services))
        mtu = att_mtu(client)
        if mtu is not None:
            values['gatt_mtu'] = mtu
        return client, connect_ms

    async def read(self, client, config):
        started = time.monotonic()
        try:
            async with asyncio.timeout(config['timeout']):
                # BlueZ can return a cached value unless an uncached read is requested.
                await client.read_gatt_char(config['characteristic'], use_cached=False)
        except (TimeoutError, asyncio.CancelledError):
            raise
        except Exception as error:
            raise self.bluez.classify(error) from None
        return (time.monotonic()-started)*1000

    async def observe_gatt(self, address, config, observation):
        observation.source, observation.probe = ACTIVE, 'gatt_'+config['gatt_mode']
        values, started, client = observation.values, time.monotonic(), None
        persistent = config['gatt_mode'] == 'read'
        # One adapter connects to one device at a time, also with concurrent sampling.
        async with self.gatt_lock:
            started = time.monotonic()
            try:
                client = self.connections.get(address)
                if client is not None and not client.is_connected:
                    self.connections.pop(address, None)
                    client = None
                if client is None:
                    client, observation.elapsed_ms = await self.open_connection(address, config, values)
                    if persistent:
                        self.connections[address] = client
                if config['characteristic']:
                    values['gatt_read'] = await self.read(client, config)
                    if persistent:
                        observation.elapsed_ms = values['gatt_read']
            except Exception as error:
                observation.fail(error, (time.monotonic()-started)*1000)
            finally:
                if client is not None and not persistent:
                    self.closing_clients.add(id(client))
                    await self.bluez.disconnect(client)
                    self.closing_clients.discard(id(client))
            values['gatt_drops'] = self.drops.get(address, 0)
            self.drops[address] = 0

    async def observe(self, device, config, diagnostics):
        observation = Observation('passive', config['passive_source'])
        if config['gatt_mode'] != 'off':
            await self.observe_gatt(device['id'], config, observation)
        elif config['passive_source'] == 'ha' and not self.ha.connected:
            self.monitor.store.take(device['id'])
            observation.fail(HAUnavailable('The Home Assistant Bluetooth stream is disconnected'))
            return observation
        self.observe_reports(device['id'], config, observation)
        return observation

    def capabilities(self, device, config):
        source, mode = config['passive_source'], config['gatt_mode']
        status, reason = self.bluez.status()
        result = {}
        passive_keys = [key for key, item in METRICS.items() if item['group'] in ('radio', 'reception')]
        for key in passive_keys:
            if source == 'none':
                result[key] = ('unsupported', 'Enable a passive source.', 'Bluetooth advertisements')
            elif source == 'bluez':
                result[key] = (status, METRICS[key]['explanation'] if status == 'supported' else reason,
                               'Local adapter (BlueZ)')
            elif key in RATE:
                result[key] = ('unsupported', 'Home Assistant suppresses identical advertisements. '
                               'Select the local BlueZ source.', 'Home Assistant Bluetooth')
            else:
                result[key] = ('supported', METRICS[key]['explanation'], 'Home Assistant Bluetooth')
        for key, item in METRICS.items():
            if item['group'] == 'gatt' or (item['group'] in ('reliability', 'timing')
                                           and key not in ('actual_interval', 'scheduling_delay')):
                if status != 'supported':
                    result[key] = (status, reason, 'Local adapter (BlueZ)')
                elif mode == 'off':
                    result[key] = ('unsupported', 'Enable a GATT probe.', 'Local adapter (BlueZ)')
                elif key == 'gatt_read' and not config['characteristic']:
                    result[key] = ('unsupported', 'Select a characteristic.', 'Local adapter (BlueZ)')
                else:
                    result[key] = ('supported', item['explanation'], 'Local adapter (BlueZ)')
        return result

    async def environment(self, config):
        sections = []
        status, reason = 'supported', ''
        try:
            await self.monitor.ensure()
        except (HAError, HAUnavailable) as error:
            status, reason = 'temporarily_unavailable', str(error)
        rows = []
        for source, item in self.monitor.scanners.items():
            mode, slots = self.monitor.modes.get(source, {}), self.monitor.allocations.get(source, {})
            rows.append([item.get('name') or source, source, item.get('adapter'),
                         item.get('scanner_type'), item.get('connectable'), mode.get('current_mode'),
                         f"{slots['free']} of {slots['slots']}" if 'slots' in slots else None])
        sections.append(dict(
            title='Home Assistant scanners', status=status, reason=reason,
            columns=['Scanner', 'Source', 'Adapter', 'Type', 'Connectable', 'Mode',
                     'Free connection slots'], rows=rows))
        now = time.time()
        latest = sorted(self.monitor.store.devices.values(),
                        key=lambda d: -(d['rssi'] if d['rssi'] is not None else -999))
        sections.append(dict(
            title='Live advertisements', status=status,
            reason='Identical advertisements are suppressed by Home Assistant. Nearby devices can '
                   'include devices that are not yours, and their addresses can change. Only selected '
                   'devices are recorded.',
            facts=[['Devices', len(latest)]],
            columns=['Name', 'Address', 'RSSI (dBm)', 'TX power (dBm)', 'Scanner', 'Connectable',
                     'Last report (s)'],
            rows=[[d.get('name'), d['address'], d['rssi'], d['tx_power'],
                   self.monitor.scanner_name(d['source']), d.get('connectable'),
                   round(max(0, now-d['time']), 1)] for d in latest[:100]]))
        bluez_status, bluez_reason = self.bluez.status()
        sections.append(dict(title='Local adapter (BlueZ)', status=bluez_status, reason=bluez_reason))
        return sections

    # Manual GATT operations -----------------------------------------------------------

    async def catalog(self, device_id, live, config):
        status, reason = self.bluez.status()
        if not device_id:
            return dict(source='none', note='Select a device to use GATT operations.', operations=[])
        if status != 'supported':
            return dict(source='none', note=reason, operations=[])
        if live:
            async with self.session(device_id, 20, config) as client:
                self.catalogs[device_id] = describe_services(client)
        services = self.catalogs.get(device_id)

        def characteristic(*properties):
            base = dict(name='characteristic', label='Characteristic', required=True)
            if services is None:
                return {**base, 'kind': 'text', 'placeholder': '2a00',
                        'help': 'Enter a UUID, or query the device to list its characteristics.'}
            return {**base, 'kind': 'choice', 'options': [
                [f"handle:{item['handle']}", f"{item['name']} | {item['uuid']} | {', '.join(item['properties'])}"]
                for service in services for item in service['characteristics']
                if set(properties) & set(item['properties'])]}

        return dict(
            source='device query' if services is not None else 'not queried',
            note=f'{len(services)} services' if services is not None else
            'Query the device to connect and list its services. This creates Bluetooth traffic.',
            operations=[
                dict(id='discover', name='Connect and discover services', fields=[],
                     description='Connect, list every service and characteristic, and disconnect.'),
                dict(id='read', name='Read characteristic', fields=[characteristic('read')],
                     description='Connect, read one value from the device, and disconnect.'),
                dict(id='notify', name='Listen for notifications',
                     fields=[characteristic('notify', 'indicate'),
                             dict(name='seconds', label='Duration (s)', kind='number', default=10,
                                  minimum=1, maximum=60, required=True)],
                     description='Connect, enable notifications for the selected time, and disconnect. '
                                 'Stores up to 500 notifications.'),
                dict(id='write', name='Write characteristic',
                     fields=[characteristic('write', 'write-without-response'),
                             dict(name='value', label='Value (hexadecimal)', kind='text', required=True,
                                  placeholder='01ff'),
                             dict(name='response', label='Request a write response', kind='boolean',
                                  default=True)],
                     description='Connect, write one value, and disconnect.',
                     impact='Writing can change the state or settings of the device. Check the device '
                            'documentation before sending.')])

    @asynccontextmanager
    async def session(self, address, timeout, config):
        if not ADDRESS.match(address):
            raise ValueError('Select a Bluetooth device')
        self.bluez.require()
        async with self.gatt_lock:
            client, _, _ = await self.bluez.connect(address, timeout, config['adapter'])
            try:
                yield client
            finally:
                await self.bluez.disconnect(client)

    @staticmethod
    def target(client, value):
        value = str(value or '').strip()
        # Catalog choices use handles because a device can repeat a UUID.
        if re.fullmatch(r'handle:\d{1,5}', value):
            key = int(value.removeprefix('handle:'))
        else:
            key = normalize_uuid(value)
            if not key:
                raise ValueError('Select a characteristic')
        item = client.services.get_characteristic(key)
        if item is None:
            raise ValueError('The device does not expose this characteristic')
        return item

    async def execute(self, device_id, operation, parameters, timeout, config):
        if operation not in ('discover', 'read', 'write', 'notify'):
            raise ValueError('Unknown operation')
        payload, seconds = b'', 0
        if operation == 'write':
            text = re.sub(r'[\s:]', '', str(parameters.get('value', ''))).removeprefix('0x')
            if not text or len(text) > 1024 or not re.fullmatch(r'(?:[0-9a-fA-F]{2})+', text):
                raise ValueError('Enter 1-512 bytes in hexadecimal')
            payload = bytes.fromhex(text)
            if type(parameters.get('response', True)) is not bool:
                raise ValueError('response must be true or false')
        elif operation == 'notify':
            seconds = number(parameters.get('seconds', 10))
            if seconds is None or not 1 <= seconds <= 60:
                raise ValueError('Duration must be 1-60 seconds')
        async with self.session(device_id, timeout, config) as client:
            if operation == 'discover':
                self.catalogs[device_id] = describe_services(client)
                return dict(services=self.catalogs[device_id], reported_mtu=att_mtu(client))
            item = self.target(client, parameters.get('characteristic'))
            base = dict(characteristic=item.uuid, handle=item.handle)
            if operation == 'notify':
                received, started = deque(maxlen=500), time.monotonic()
                async with asyncio.timeout(timeout):
                    await client.start_notify(item, lambda _, data: received.append(dict(
                        offset_ms=round((time.monotonic()-started)*1000, 1), value=bytes(data).hex())))
                await asyncio.sleep(seconds)
                return {**base, 'duration_s': seconds, 'notifications': list(received)}
            async with asyncio.timeout(timeout):
                if operation == 'write':
                    await client.write_gatt_char(item, payload,
                                                 response=parameters.get('response', True))
                    return {**base, 'written': payload.hex()}
                data = bytes(await client.read_gatt_char(item, use_cached=False))
            text = data.decode('utf-8', 'replace')
            return {**base, 'length': len(data), 'hex': data.hex(),
                    'text': text if text.isprintable() else None}
