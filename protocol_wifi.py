"""Wi-Fi: network probes plus radio values reported by Matter, devices, and Home Assistant."""
import base64
import ipaddress
import re
import socket
import time
from urllib.parse import quote, urlsplit

from aiohttp import ClientError

import network_probes
from ha_client import HAError, HAUnavailable
from protocol_core import (ACTIVE, Definition, Driver, InfrastructureError, Observation,
                           age_seconds, counter_delta, metric, number, numeric,
                           request_metrics, setting)

WIFI_CLUSTER = 54
WIFI_ATTRIBUTES = {
    0: 'bssid', 1: 'security', 2: 'wifi_version', 3: 'channel', 4: 'rssi', 5: 'beacon_lost',
    6: 'beacon_received', 7: 'multicast_rx', 8: 'multicast_tx', 9: 'unicast_rx', 10: 'unicast_tx',
    11: 'max_rate', 12: 'overruns'}
SECURITY = {0: 'Unspecified', 1: 'None', 2: 'WEP', 3: 'WPA', 4: 'WPA2', 5: 'WPA3'}
WIFI_VERSIONS = {0: '802.11a', 1: '802.11b', 2: '802.11g', 3: '802.11n', 4: '802.11ac',
                 5: '802.11ax', 6: '802.11ah'}
VENDORS = {'shelly': 'Shelly', 'tasmota': 'Tasmota', 'wled': 'WLED'}
PROBE_ERRORS = (OSError, TimeoutError, ClientError, ValueError)


def host_name(value):
    """Accept a host name, IPv4 address, or IPv6 address. URLs and credentials are rejected."""
    value = str(value or '').strip().strip('[]')
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    if len(value) <= 253 and re.fullmatch(
            r'(?:[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?\.)*'
            r'[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?', value):
        return value.lower()
    raise ValueError(f'Invalid host name or IP address: {value[:80]}')


def parse_targets(text):
    """Parse one target per line: 'Name = host', 'host', or either form with ':port'."""
    result = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        label, separator, target = line.rpartition('=')
        target, port = target.strip(), None
        match = re.fullmatch(r'(\[[^\]]+\]|[^:\[\]]+):(\d{1,5})', target)
        if match:
            target, port = match.group(1), int(match.group(2))
            if not 1 <= port <= 65535:
                raise ValueError('Target ports must be 1-65535')
        host = host_name(target)
        result.append(dict(host=host, port=port, name=label.strip()[:100] if separator else host))
    if len(result) > 64:
        raise ValueError('Enter up to 64 manual targets')
    return result


def targets_text(value):
    parse_targets(value)
    return value


def http_path(value):
    if not value.startswith('/') or not value.isprintable() or re.search(r'[\s#\\]', value):
        raise ValueError('The HTTP path must start with / and cannot contain spaces or fragments')
    return value


def url_host(host):
    return f'[{host}]' if ':' in host else host


def valid_rssi(value):
    value = number(value)
    return value if value is not None and -127 < value < 0 else None


def mac_address(value):
    """Decode a Matter BSSID, which Matter Server represents as base64."""
    if isinstance(value, str):
        if re.fullmatch(r'(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}', value):
            return value.upper()
        try:
            raw = base64.b64decode(value, validate=True)
        except ValueError:
            return None
        if len(raw) == 6:
            return ':'.join(f'{byte:02X}' for byte in raw)
    return None


def wifi_channel(frequency):
    """Convert an access point frequency in MHz to (band, channel)."""
    if frequency == 2484:
        return '2.4 GHz', 14
    if 2412 <= frequency <= 2472:
        return '2.4 GHz', (frequency-2407)//5
    if 5955 <= frequency <= 7115:
        return '6 GHz', (frequency-5950)//5
    if 5000 <= frequency < 5955:
        return '5 GHz', (frequency-5000)//5
    return None, None


def metrics():
    result = {}

    def add(key, label, unit, group, text, kind='measured', **options):
        result.update(metric(key, label, unit, group, text, kind, **options))

    radio = ('Measured by the device and obtained from Matter, its local API, or a Home Assistant '
             'entity. Each source and access point is a separate link. The value can be older than '
             'this sample.')
    add('last_rssi', 'Device RSSI', 'dBm', 'radio', radio, link='last_rssi')
    add('signal_percent', 'Reported signal quality', '%', 'radio',
        radio+' Manufacturers calculate this percentage differently. It is not converted to dBm.',
        link='signal_percent')
    add('report_age', 'Age of the Home Assistant signal value', 's', 'radio',
        'Based on the last report time in Home Assistant. Other sources do not provide the '
        'measurement time.', 'derived', link='age_s')
    add('channel', 'Wi-Fi channel', '', 'radio', radio)
    add('bssid', 'Access point BSSID', '', 'radio', radio)
    add('ssid', 'Network name', '', 'radio', radio)
    add('roams', 'Observed access point changes', 'changes', 'radio',
        'BSSID changes observed from the same source. Short changes between diagnostics can be missed.',
        stat=('sum', 'bssid_changed'))
    matter = 'Reported by the Matter Wi-Fi Network Diagnostics cluster. Optional attributes can be missing.'
    add('wifi_version', 'Wi-Fi version', '', 'radio', matter)
    add('security', 'Wi-Fi security', '', 'radio', matter)
    add('max_rate', 'Current maximum rate', 'Mbit/s', 'radio',
        matter+' This is a link rate, not measured throughput.', plot=True)
    delta = matter+' Calculated between two diagnostics. Counter resets are shown as unknown.'
    add('beacon_loss', 'Beacon loss between diagnostics', '%', 'radio',
        delta+' Lost beacons / (lost + received beacons).', 'derived', plot=True)
    for key, label in [('beacon_lost', 'Lost beacon counter'),
                       ('beacon_received', 'Received beacon counter'),
                       ('unicast_rx', 'Unicast packets received'),
                       ('unicast_tx', 'Unicast packets sent'),
                       ('multicast_rx', 'Multicast packets received'),
                       ('multicast_tx', 'Multicast packets sent'), ('overruns', 'Packet overruns')]:
        add(key, label, 'count', 'radio', matter+' Device counter; its start time may be unknown.')
    add('reconnects', 'Wi-Fi connection counter', 'connections', 'radio',
        'Reported by Tasmota as LinkCount. Other supported device APIs do not provide it.')

    path = ('Includes Home Assistant, Ethernet, access points, and the device. It is not limited to the '
            'Wi-Fi link. Test the gateway as a reference to help locate delay or loss.')
    icmp = 'ICMP probes only. '+path
    add('packets_sent', 'Echo requests sent', 'packets', 'network', icmp, stat=('sum', 'burst_sent'))
    add('packets_received', 'Echo replies received', 'packets', 'network', icmp,
        stat=('sum', 'burst_received'))
    add('packet_loss', 'ICMP round-trip packet loss', '%', 'network',
        icmp+' It includes lost requests and replies, so it is not one-way or radio loss. Some devices '
        'limit ICMP.', stat=('loss', 'burst_sent', 'burst_received'))
    add('burst_loss', 'ICMP loss in the sample', '%', 'network', icmp, 'derived', plot=True)
    add('burst_min', 'Minimum RTT in the sample', 'ms', 'network', icmp, plot=True)
    add('burst_max', 'Maximum RTT in the sample', 'ms', 'network', icmp, plot=True)
    add('burst_jitter', 'Jitter in the sample', 'ms', 'network',
        icmp+' Mean absolute difference between consecutive replies. Requires at least two replies.',
        'derived', plot=True)
    add('ttl', 'Received TTL', '', 'network',
        'TTL or hop limit in the last ICMP reply. It does not directly give the number of hops because '
        'the initial value is unknown.')
    add('dns_time', 'Name resolution time', 'ms', 'network',
        'Resolver duration when the target is a host name. It can use a cached response. Excluded from '
        'ICMP and TCP duration.', plot=True)
    http = 'HTTP probes only, using a new connection for each sample. '
    add('http_status', 'HTTP status', '', 'network',
        http+'Any HTTP response proves connectivity, including 401 and 404.')
    add('ttfb', 'Time to first byte', 'ms', 'network',
        http+'Includes name resolution, TCP, TLS, the request, and server processing.', plot=True)
    add('throughput', 'HTTP download throughput', 'Mbit/s', 'network',
        http+'Available only for transfers of at least 64 KiB. The server, device, and entire network '
        'path can limit this value.', plot=True)
    add('mean_throughput', 'Mean HTTP download throughput', 'Mbit/s', 'network',
        http+'Mean of the valid transfers.', stat=('mean', 'throughput'))

    external = 'requires_external_instrumentation'
    for key, label, unit, reason in [
            ('snr', 'Signal-to-noise ratio', 'dB',
             'Requires noise measured by the same receiver. The supported sources do not report it.'),
            ('noise_floor', 'Noise floor', 'dBm', 'Requires access point or radio instrumentation.'),
            ('channel_utilization', 'Channel utilization', '%',
             'Requires access point data or a monitor-mode adapter.'),
            ('mcs', 'MCS and spatial streams', '', 'Requires access point data or packet capture.'),
            ('mac_retries', '802.11 retries', '%', 'Requires access point data or packet capture.'),
            ('ap_rssi', 'RSSI measured by the access point', 'dBm',
             'Requires an access point integration. Compatible Home Assistant entities are listed with '
             'their original source and are not assumed to be access point measurements.'),
            ('one_way_delay', 'One-way delay', 'ms',
             'Requires synchronized clocks and software on both devices.')]:
        add(key, label, unit, 'network' if key == 'one_way_delay' else 'radio', reason,
            unavailable=(external, reason))
    result.update(request_metrics('network or Matter probes'))
    return result


METRICS = metrics()
REQUESTS = ['requests', 'successful', 'failed', 'success_rate', 'timeout_rate', 'availability',
            'read_duration', 'mean_latency', 'p95', 'jitter', 'actual_interval']
RADIO = ['last_rssi', 'signal_percent', 'report_age', 'channel', 'bssid', 'roams']
ICMP = ['packets_sent', 'packets_received', 'packet_loss', 'burst_loss', 'burst_jitter', 'ttl']
HTTP = ['http_status', 'ttfb', 'throughput', 'mean_throughput', 'dns_time']
MATTER = [key for key, item in METRICS.items() if item['group'] == 'radio' and not item['unavailable']]

DEFINITION = Definition(
    'wifi', 'Wi-Fi',
    {'radio': 'Radio Performance', 'network': 'Network Performance',
     'reliability': 'Communication Reliability', 'timing': 'Timing Performance'},
    METRICS, RADIO+REQUESTS+ICMP,
    {'Custom Experiment': {},
     'Distance and Range Test': {'metrics': RADIO+REQUESTS+ICMP},
     'Packet Loss and Jitter Test': {'probe': 'icmp', 'ping_count': 10, 'ping_spacing_ms': 100,
                                     'interval': 5.0, 'metrics': REQUESTS+ICMP+['burst_min', 'burst_max']},
     'TCP Service Availability Test': {'probe': 'tcp', 'metrics': REQUESTS+['dns_time']+[
         'disconnections', 'maximum_outage', 'total_outage', 'recovery_time']},
     'HTTP Response and Throughput Test': {'probe': 'http', 'interval': 10.0, 'timeout': 30.0,
                                           'http_max_kib': 10240, 'metrics': REQUESTS+HTTP},
     'Matter over Wi-Fi Diagnostics': {'probe': 'matter', 'metrics': REQUESTS+MATTER},
     'Roaming Test': {'interval': .5, 'radio_interval': 2.0, 'metrics': RADIO+REQUESTS+ICMP},
     'Passive Signal Monitoring': {'probe': 'none', 'interval': 10.0, 'radio_interval': 10.0,
                                   'metrics': RADIO+['actual_interval']},
     'Full Characterization': {'metrics': list(METRICS)}},
    settings={
        'targets': setting(
            'devices', 'Manual targets',
            'One per line: Name = host or host:port. Use this for a gateway, access point, server, or '
            'a device not found automatically. Save, then refresh the device list.', 'textarea', '',
            maximum=10000, validator=targets_text),
        'probe': setting(
            'acquisition', 'Probe',
            'Automatic uses ICMP when a network address is known, and Matter for other Matter Wi-Fi '
            'devices. Matter reads the Wi-Fi diagnostics cluster. None uses passive signal values only.',
            'choice', 'auto', options=[
                ('auto', 'Automatic'), ('icmp', 'ICMP echo (ping)'), ('tcp', 'TCP connection'),
                ('http', 'HTTP GET'), ('matter', 'Matter remote read'), ('none', 'None (passive)')]),
        'port': numeric('acquisition', 'TCP / HTTP port',
                        'Used when the manual target does not include a port.', 80, 1, 65535, True),
        'ping_count': numeric('acquisition', 'ICMP echo requests per sample',
                              'Use several requests to measure loss and jitter in each sample.',
                              1, 1, 100, True),
        'ping_spacing_ms': numeric('acquisition', 'ICMP spacing (ms)',
                                   'Time between requests in a sample. The full burst must fit in the '
                                   'probe timeout.', 200, 20, 10000),
        'ping_size': numeric('acquisition', 'ICMP payload size (bytes)',
                             'Values above the network MTU can cause fragmentation.', 56, 24, 8000, True),
        'http_scheme': setting('acquisition', 'HTTP scheme', 'Set the matching port as well.', 'choice',
                               'http', options=[('http', 'HTTP'), ('https', 'HTTPS')]),
        'http_path': setting('acquisition', 'HTTP path',
                             'For throughput, use a file of at least 64 KiB. GET requests can trigger '
                             'actions on some devices, so use a read-only path.', 'text', '/',
                             maximum=1000, validator=http_path),
        'http_max_kib': numeric('acquisition', 'Maximum HTTP download (KiB)',
                                'Stop each download after this amount. Large downloads repeated at short '
                                'intervals can saturate the network.', 1024, 1, 102400, True),
        'http_verify_tls': setting('acquisition', 'Verify HTTPS certificates',
                                   'Turn off only to test a local device with a self-signed certificate.',
                                   'boolean', True),
        'ha_signal': setting('acquisition', 'Home Assistant signal entities',
                             'Read existing signal strength entities. This does not contact the device.',
                             'boolean', True),
        'matter_diagnostics': setting(
            'acquisition', 'Matter Wi-Fi diagnostics',
            'Actively read the Wi-Fi diagnostics of selected Matter devices at the diagnostics '
            'interval. This creates Matter traffic.', 'boolean', True),
        'device_api': setting(
            'acquisition', 'Local device APIs',
            'Opt-in read-only HTTP requests to selected Shelly, Tasmota, and WLED devices. Other devices '
            'are never contacted this way. Devices that require a password are not supported.',
            'boolean', False)},
    conditions=[('access_point', 'Access point model and location', 'text'),
                ('wifi_band', 'Wi-Fi band', 'text'), ('wifi_channel', 'Recorded Wi-Fi channel', 'number'),
                ('channel_width_mhz', 'Channel width (MHz)', 'number'),
                ('network_load', 'Network load during the test', 'text')],
    introduction='ICMP, TCP, HTTP, and Matter probes, with radio values from the device when available.')


class WiFiDriver(Driver):
    definition = DEFINITION

    def __init__(self, ha, rpc, matter_devices):
        self.ha, self.rpc, self.matter_devices = ha, rpc, matter_devices
        self.previous, self.api_paths, self.errors = {}, {}, []
        self.access_points = []

    # Inventory ------------------------------------------------------------------------

    async def discover_matter(self):
        nodes = {str(n['node_id']): n for n in await self.rpc('get_nodes')}
        result = []
        for device in await self.matter_devices():
            attributes = (nodes.get(device['id']) or {}).get('attributes', {})
            paths = {}
            for path in attributes:
                parts = path.split('/')
                if len(parts) == 3 and parts[1] == str(WIFI_CLUSTER) and int(parts[2]) in WIFI_ATTRIBUTES:
                    paths[path] = WIFI_ATTRIBUTES[int(parts[2])]
            if paths:
                result.append(dict(
                    id='matter:'+device['id'], node_id=int(device['id']), matter_paths=paths,
                    name=device['name'], area=device.get('area'), manufacturer=device.get('manufacturer'),
                    model=device.get('product_name'), ha_device_id=device.get('ha_device_id'),
                    available=device.get('available'), host=None, port=None, vendor=None,
                    signal_entities=[], evidence='Matter Wi-Fi diagnostics'))
        return result

    async def network_addresses(self):
        """Map MAC addresses to IP addresses already seen by the Home Assistant DHCP integration."""
        try:
            event = await self.ha.snapshot('dhcp/subscribe_discovery')
        except HAError:
            return {}
        return {item['mac_address'].upper(): item for item in (event or {}).get('add', [])
                if item.get('mac_address') and item.get('ip_address')}

    async def discover_ha(self):
        (registry, entities, areas), addresses = \
            await self.ha.registries(), await self.network_addresses()
        signals = {}
        for entity in entities:
            device_class = entity.get('device_class') or entity.get('original_device_class')
            name = (entity.get('entity_id', '')+' '+str(entity.get('translation_key') or '')).lower()
            # Registry lists can omit the device class, so also recognize common entity names.
            signal = device_class == 'signal_strength' or (
                entity.get('entity_id', '').startswith('sensor.') and re.search(
                    r'rssi|wifi_signal|wi_fi_signal|signal_strength', name))
            if signal and entity.get('device_id') and not entity.get('disabled_by'):
                signals.setdefault(entity['device_id'], []).append(entity['entity_id'])
        result = []
        for device in registry:
            connections = device.get('connections', [])
            # Bluetooth, Zigbee, and Z-Wave use other connection types.
            macs = [str(value).upper() for kind, value in connections if kind == 'mac']
            if not macs or device.get('disabled_by'):
                continue
            url_address = urlsplit(device.get('configuration_url') or '')
            address = next((addresses[mac]['ip_address'] for mac in macs if mac in addresses), None)
            if address is None and url_address.scheme in ('http', 'https') and url_address.hostname:
                address = url_address.hostname
            try:
                address = host_name(address) if address else None
            except ValueError:
                address = None
            domains = {parts[0] for parts in device.get('identifiers', []) if parts}
            vendor = next((domain for domain in VENDORS if domain in domains), None)
            found = sorted(signals.get(device['id'], []))
            if not address and not found:
                continue
            result.append(dict(
                id='ha:'+device['id'], name=device.get('name_by_user') or device.get('name') or macs[0],
                area=areas.get(device.get('area_id')), manufacturer=device.get('manufacturer'),
                model=device.get('model'), ha_device_id=device['id'], mac=macs[0], host=address,
                port=None, vendor=vendor, signal_entities=found, available=None,
                evidence='Signal entity' if found else 'Network device; Wi-Fi not confirmed'))
        return result

    async def discover(self, config):
        self.errors, result = [], []
        try:
            matter = await self.discover_matter()
        except Exception as error:
            # The Matter Server is optional for Wi-Fi tests.
            matter = []
            self.errors.append('Matter: '+(str(error) or type(error).__name__))
        try:
            home_assistant = await self.discover_ha()
        except (HAError, HAUnavailable) as error:
            home_assistant = []
            self.errors.append('Home Assistant: '+str(error))
        by_device = {d['ha_device_id']: d for d in home_assistant}
        for device in matter:
            known = by_device.pop(device['ha_device_id'], None) if device['ha_device_id'] else None
            if known:
                device.update({key: known[key] for key in ('host', 'mac', 'signal_entities')})
            result.append(device)
        result += by_device.values()
        for target in parse_targets(config['targets']):
            suffix = f":{target['port']}" if target['port'] else ''
            result.append(dict(
                id=f"host:{target['host']}{suffix}", name=target['name'], area=None, manufacturer=None,
                model=None, ha_device_id=None, available=None, host=target['host'], port=target['port'],
                vendor=None, signal_entities=[], evidence='Manual target; Wi-Fi not confirmed'))
        unique = {device['id']: device for device in result}
        for device in unique.values():
            device['summary'] = ' | '.join(str(part) for part in (
                device['host'] or 'Network address unknown', device['evidence'],
                f"{len(device['signal_entities'])} signal entities" if device['signal_entities'] else None,
                VENDORS.get(device['vendor']),
                'Unavailable' if device['available'] is False else None) if part)
        if not unique and self.errors:
            raise RuntimeError(' | '.join(self.errors))
        order = {'Matter Wi-Fi diagnostics': 0, 'Signal entity': 1}
        return sorted(unique.values(), key=lambda d: (
            d['id'].startswith('host:') is False, order.get(d['evidence'], 2), d['name'].lower()))

    @staticmethod
    def probe_for(device, config):
        if config['probe'] != 'auto':
            return config['probe']
        return 'icmp' if device['host'] else 'matter' if device.get('node_id') is not None else None

    def uses_matter(self, device, config):
        return device.get('node_id') is not None and (
            config['matter_diagnostics'] or self.probe_for(device, config) == 'matter')

    def signal_sources(self, device, config):
        return ((config['ha_signal'] and device['signal_entities'])
                or (config['matter_diagnostics'] and device.get('node_id') is not None)
                or (config['device_api'] and device['vendor'] and device['host']))

    async def prepare(self, devices, config):
        self.previous, self.api_paths = {}, {}
        for device in devices:
            probe = self.probe_for(device, config)
            if probe is None:
                raise ValueError(f"{device['name']}: the network address is unknown. Add a manual target "
                                 'or select no probe.')
            if probe in ('icmp', 'tcp', 'http') and not device['host']:
                raise ValueError(f"{device['name']}: the network address is unknown. Add a manual target.")
            if probe == 'matter' and device.get('node_id') is None:
                raise ValueError(f"{device['name']}: Matter Wi-Fi diagnostics are not available.")
            if probe == 'none' and not self.signal_sources(device, config):
                raise ValueError(f"{device['name']}: no enabled signal source is available. Select a probe.")
            if probe == 'icmp':
                if (config['ping_count']-1)*config['ping_spacing_ms']/1000+.2 > config['timeout']:
                    raise ValueError('The ICMP burst does not fit in the probe timeout. Reduce the count '
                                     'or spacing, or increase the timeout.')
                # Check permission now, so a missing permission does not look like device failure.
                try:
                    network_probes.open_ping_socket(socket.AF_INET)[0].close()
                except network_probes.PingPermissionError as error:
                    raise ValueError(str(error)) from None

    # Acquisition ------------------------------------------------------------------------

    @staticmethod
    def url(device, config):
        port = device['port'] or config['port']
        return f"{config['http_scheme']}://{url_host(device['host'])}:{port}{config['http_path']}"

    async def run_probe(self, probe, device, config, observation):
        values, timeout = observation.values, config['timeout']
        if probe == 'icmp':
            result = await network_probes.ping(
                device['host'], config['ping_count'], config['ping_spacing_ms'], config['ping_size'], timeout)
            values.update(burst_sent=result['sent'], burst_received=result['received'],
                          burst_loss=result['loss'], burst_min=result['min_ms'],
                          burst_max=result['max_ms'], burst_jitter=result['jitter_ms'], ttl=result['ttl'])
            observation.raw['icmp'] = result
            if not result['received']:
                raise TimeoutError(f"No reply to {result['sent']} ICMP echo requests (timeout)")
            elapsed = result['mean_ms']
        elif probe == 'tcp':
            result = await network_probes.tcp_connect(
                device['host'], device['port'] or config['port'], timeout)
            observation.raw['tcp'], elapsed = result, result['connect_ms']
        elif probe == 'http':
            result = await network_probes.http_get(
                self.url(device, config), timeout, config['http_max_kib']*1024, config['http_verify_tls'])
            values.update(http_status=result['status'], ttfb=result['ttfb_ms'],
                          throughput=result['throughput_mbps'])
            observation.raw['http'], elapsed = result, result['total_ms']
        else:
            return await self.read_matter(device, config, observation)
        try:
            ipaddress.ip_address(device['host'])
        except ValueError:
            if 'dns_ms' in result:
                values['dns_time'] = result['dns_ms']
        return elapsed

    async def read_matter(self, device, config, observation):
        paths = list(device['matter_paths'])
        started = time.monotonic()
        try:
            data = await self.rpc('read_attribute', {
                'node_id': device['node_id'], 'attribute_path': paths}, config['timeout'])
        except TimeoutError:
            raise
        except (ClientError, OSError) as error:
            raise InfrastructureError(
                'Matter Server is unreachable ('+type(error).__name__+')') from None
        except RuntimeError as error:
            if str(error) == 'Matter Server closed connection':
                raise InfrastructureError(str(error)) from None
            raise
        elapsed = (time.monotonic()-started)*1000
        if not isinstance(data, dict) or not any(data.get(path) is not None for path in paths):
            raise RuntimeError('Requested Wi-Fi attributes are missing or null')
        self.matter_values(device, data, observation)
        return elapsed

    def matter_values(self, device, data, observation):
        values = {name: data[path] for path, name in device['matter_paths'].items()
                  if data.get(path) is not None}
        observation.raw['matter'] = data
        previous, state = self.previous.setdefault(device['id'], {}), {}
        rssi, bssid = valid_rssi(values.pop('rssi', None)), mac_address(values.pop('bssid', None))
        if 'security' in values:
            values['security'] = SECURITY.get(values['security'], f"Unknown ({values['security']})")
        if 'wifi_version' in values:
            values['wifi_version'] = WIFI_VERSIONS.get(
                values['wifi_version'], f"Unknown ({values['wifi_version']})")
        if 'max_rate' in values:
            rate = number(values.pop('max_rate'))
            if rate is not None:
                values['max_rate'] = rate/1e6
        lost = counter_delta(previous.get('beacon_lost'), values.get('beacon_lost'))
        received = counter_delta(previous.get('beacon_received'), values.get('beacon_received'))
        if lost is not None and received is not None and lost+received:
            values['beacon_loss'] = 100*lost/(lost+received)
        for key in ('beacon_lost', 'beacon_received'):
            state[key] = values.get(key)
        previous.update(state)
        observation.values.update(values)
        self.link(device, observation, 'Matter', rssi=rssi, bssid=bssid)

    def link(self, device, observation, source, *, rssi=None, percent=None, bssid=None, age=None):
        if bssid:
            key = 'bssid:'+source
            previous = self.previous.setdefault(device['id'], {})
            if key in previous:
                observation.values['bssid_changed'] = \
                    observation.values.get('bssid_changed', 0)+(previous[key] != bssid)
            previous[key] = bssid
            observation.values['bssid'] = bssid
        if rssi is not None or percent is not None:
            observation.links.append(dict(
                neighbor=source+(' | '+bssid if bssid else ''), last_rssi=rssi,
                signal_percent=percent, age_s=age))

    async def read_entities(self, device, observation):
        for entity_id in device['signal_entities'][:8]:
            state = await self.ha.entity_state(entity_id)
            value = number(state.get('state'))
            unit = (state.get('attributes') or {}).get('unit_of_measurement')
            updated = state.get('last_reported') or state.get('last_updated')
            observation.raw.setdefault('entities', {})[entity_id] = dict(
                state=state.get('state'), unit=unit, last_reported=updated)
            if value is None:
                continue  # unknown and unavailable are not measurements.
            age = age_seconds(updated)
            # dB values have no common reference, so do not label them as dBm.
            if unit == 'dBm':
                self.link(device, observation, entity_id, rssi=valid_rssi(value), age=age)
            elif unit == '%' and 0 <= value <= 100:
                self.link(device, observation, entity_id, percent=value, age=age)

    async def vendor_status(self, device, timeout):
        """Return normalized values from documented read-only endpoints."""
        base, vendor = f"http://{url_host(device['host'])}", device['vendor']
        if vendor == 'shelly':
            paths = [self.api_paths[device['id']]] if device['id'] in self.api_paths \
                else ['/rpc/WiFi.GetStatus', '/status']
            error = None
            for path in paths:  # Gen2 and newer devices, then Gen1.
                try:
                    data = await network_probes.get_json(base+path, timeout)
                except PermissionError:
                    raise
                except (ClientError, ValueError) as failure:
                    error = failure
                    continue
                self.api_paths[device['id']] = path
                data = data if path.startswith('/rpc') else data.get('wifi_sta') or {}
                return dict(rssi=data.get('rssi'), ssid=data.get('ssid'), bssid=data.get('bssid'),
                            channel=data.get('channel'))
            raise error
        if vendor == 'tasmota':
            data = await network_probes.get_json(base+'/cm?cmnd='+quote('Status 11'), timeout)
            data = (data.get('StatusSTS') or {}).get('Wifi') or {}
            # Tasmota "RSSI" is a percentage, and "Signal" is the value in dBm.
            return dict(rssi=data.get('Signal'), percent=data.get('RSSI'), ssid=data.get('SSId'),
                        bssid=data.get('BSSId'), channel=data.get('Channel'),
                        reconnects=data.get('LinkCount'))
        if vendor == 'wled':
            data = (await network_probes.get_json(base+'/json/info', timeout)).get('wifi') or {}
            return dict(rssi=data.get('rssi'), percent=data.get('signal'), bssid=data.get('bssid'),
                        channel=data.get('channel'))
        raise ValueError('No supported local API for this device')

    async def read_vendor(self, device, config, observation):
        data = await self.vendor_status(device, min(config['timeout'], 5))
        observation.raw['device_api'] = data
        for key in ('ssid', 'channel', 'reconnects'):
            if data.get(key) not in (None, ''):
                observation.values[key] = data[key]
        percent = number(data.get('percent'))
        self.link(device, observation, VENDORS[device['vendor']]+' API', rssi=valid_rssi(data.get('rssi')),
                  percent=percent if percent is not None and 0 <= percent <= 100 else None,
                  bssid=mac_address(data.get('bssid')))

    async def diagnostics(self, device, config, observation, matter_done):
        """Collect independent signal sources. One failed source does not affect the others."""
        sources = []
        if config['ha_signal'] and device['signal_entities']:
            sources.append(('home_assistant', self.read_entities(device, observation)))
        if config['matter_diagnostics'] and device.get('node_id') is not None and not matter_done:
            sources.append(('matter', self.read_matter(device, config, observation)))
        if config['device_api'] and device['vendor'] and device['host']:
            sources.append(('device_api', self.read_vendor(device, config, observation)))
        errors = {}
        for name, operation in sources:
            try:
                await operation
            except Exception as error:
                errors[name] = str(error) or type(error).__name__
        if errors:
            observation.raw['diagnostics_errors'] = errors
        return bool(sources) and len(errors) == len(sources)

    async def observe(self, device, config, diagnostics):
        probe = self.probe_for(device, config)
        observation = Observation('passive', 'signal_sources')
        if probe != 'none':
            observation.source, observation.probe = ACTIVE, probe
            started = time.monotonic()
            try:
                observation.elapsed_ms = await self.run_probe(probe, device, config, observation)
            except (HAError, HAUnavailable, RuntimeError, *PROBE_ERRORS) as error:
                observation.fail(error, (time.monotonic()-started)*1000)
        if diagnostics or probe == 'none':
            failed = await self.diagnostics(device, config, observation, matter_done=probe == 'matter')
            if failed and probe == 'none':
                observation.ok = False
                observation.error = ' | '.join(
                    f'{key}: {text}' for key, text in observation.raw['diagnostics_errors'].items())
        return observation

    def capabilities(self, device, config):
        probe, result = self.probe_for(device, config), {}
        matter = set((device.get('matter_paths') or {}).values()) if config['matter_diagnostics'] \
            or probe == 'matter' else set()
        vendor = device['vendor'] if config['device_api'] and device['host'] else None
        entities = bool(config['ha_signal'] and device['signal_entities'])
        radio = {
            'last_rssi': 'rssi' in matter or entities or vendor, 'bssid': 'bssid' in matter or vendor,
            'signal_percent': entities or vendor in ('tasmota', 'wled'), 'report_age': entities,
            'channel': 'channel' in matter or vendor, 'ssid': vendor in ('shelly', 'tasmota'),
            'roams': 'bssid' in matter or vendor,
            'beacon_loss': {'beacon_lost', 'beacon_received'} <= matter,
            'reconnects': vendor == 'tasmota'}
        for key, item in METRICS.items():
            group = item['group']
            if group == 'radio':
                supported = radio.get(key, key in matter)
                result[key] = ('supported' if supported else 'unsupported', item['explanation'] if supported
                               else 'No enabled source reports this value for the device.',
                               'Device-reported values')
            elif key in ('http_status', 'ttfb', 'throughput', 'mean_throughput'):
                result[key] = ('supported' if probe == 'http' else 'unsupported',
                               item['explanation'] if probe == 'http' else 'Select the HTTP probe.',
                               'Network probe')
            elif key == 'dns_time':
                supported = probe in ('icmp', 'tcp')
                result[key] = ('supported' if supported else 'unsupported',
                               item['explanation'] if supported else 'Select the ICMP or TCP probe.',
                               'Network probe')
            elif group == 'network':
                result[key] = ('supported' if probe == 'icmp' else 'unsupported',
                               item['explanation'] if probe == 'icmp' else 'Select the ICMP probe.',
                               'Network probe')
            elif key not in ('actual_interval', 'scheduling_delay') and probe in ('none', None):
                result[key] = ('unsupported', 'Select a probe.', 'Network probe')
        return result

    # Network view and manual operations ---------------------------------------------------

    async def interfaces(self):
        return (await self.ha.supervisor('/network/info')).get('interfaces') or []

    async def environment(self, config):
        sections = []
        try:
            interfaces = await self.interfaces()
            sections.append(dict(
                title='Home Assistant network interfaces', status='supported',
                reason='Signal is a percentage reported by NetworkManager. It describes the Home '
                       'Assistant host, not the selected devices.',
                columns=['Interface', 'Type', 'Connected', 'Primary', 'IPv4', 'Gateway', 'Wi-Fi network',
                         'Signal (%)'],
                rows=[[i.get('interface'), i.get('type'), i.get('connected'), i.get('primary'),
                       ', '.join((i.get('ipv4') or {}).get('address') or []),
                       (i.get('ipv4') or {}).get('gateway'), (i.get('wifi') or {}).get('ssid'),
                       (i.get('wifi') or {}).get('signal')] for i in interfaces]))
        except HAError as error:
            permission = error.code == 'forbidden'
            sections.append(dict(
                title='Home Assistant network interfaces',
                status='requires_additional_permissions' if permission else 'temporarily_unavailable',
                reason='Set hassio_api: true in config.yaml and rebuild the app.' if permission
                else str(error)))
        except HAUnavailable as error:
            sections.append(dict(title='Home Assistant network interfaces',
                                 status='temporarily_unavailable', reason=str(error)))
        try:
            devices = await self.discover(config)
            reason = ' | '.join(self.errors)
        except RuntimeError as error:
            devices, reason = [], str(error)
        sections.append(dict(
            title='Device inventory', status='temporarily_unavailable' if reason else 'supported',
            reason=reason or 'A network address alone does not prove that a device uses Wi-Fi.',
            columns=['Device', 'Address', 'Evidence', 'Signal entities', 'Local API'],
            rows=[[d['name'], d['host'], d['evidence'], ', '.join(d['signal_entities']),
                   VENDORS.get(d['vendor'])] for d in devices]))
        return sections

    async def channels(self):
        """Known 2.4 GHz channels from the Matter cache and the last manual scan. No scan is started."""
        found = {}
        for point in self.access_points:
            if point['band'] == '2.4 GHz':
                found.setdefault(point['channel'], []).append(point['ssid'] or 'Hidden network')
        try:
            nodes = await self.rpc('get_nodes')
        except Exception:
            nodes = []  # The Matter Server is optional for this overview.
        for node in nodes:
            for path, value in node.get('attributes', {}).items():
                if path.split('/')[1:] == [str(WIFI_CLUSTER), '3'] and type(value) is int \
                        and 1 <= value <= 14:
                    found.setdefault(value, []).append('Matter Wi-Fi device')
        return [('Wi-Fi ('+', '.join(sorted(set(names))[:3])+')', channel)
                for channel, names in sorted(found.items())]

    async def catalog(self, device_id, live, config):
        host = [] if device_id else [dict(name='host', label='Host name or IP address', kind='text',
                                          required=True, placeholder='192.168.1.1')]

        def integer(name, label, default, low, high):
            return dict(name=name, label=label, kind='number', default=default, minimum=low,
                        maximum=high, integer=True, required=True)

        operations = []
        device = None
        if device_id:
            device = next((d for d in await self.discover(config) if d['id'] == device_id), None)
            if device is None:
                raise ValueError('Device not found')
        if not device or device['host']:
            port = (device or {}).get('port') or config['port']
            operations = [
                dict(id='ping', name='Ping (ICMP)', description='Send one ICMP burst.', fields=[
                    *host, integer('count', 'Echo requests', 10, 1, 100),
                    integer('spacing_ms', 'Spacing (ms)', 200, 20, 10000),
                    integer('size', 'Payload (bytes)', 56, 24, 8000)]),
                dict(id='tcp', name='TCP connections', fields=[
                    *host, integer('port', 'Port', port, 1, 65535),
                    integer('count', 'Connections', 5, 1, 20)],
                    description='Open and close sequential TCP connections. No application data is sent.'),
                dict(id='dns', name='Resolve name', fields=[*host],
                     description='Resolve the name using the app resolver. The result can be cached.'),
                dict(id='http', name='HTTP GET', fields=[
                    *host, dict(name='scheme', label='Scheme', kind='choice', default='http',
                                options=[['http', 'HTTP'], ['https', 'HTTPS']], required=True),
                    integer('port', 'Port', port, 1, 65535),
                    dict(name='path', label='Path', kind='text', default='/', required=True),
                    integer('max_kib', 'Maximum download (KiB)', 1024, 1, 102400)],
                    description='Measure one GET. Redirects are not followed, and the response content is '
                                'not displayed or stored.',
                    impact='A GET request can trigger an action on some devices. Use a read-only path.')]
        if device and (device.get('node_id') is not None or device['signal_entities']
                       or (device['vendor'] and device['host'])):
            operations.append(dict(
                id='radio', name='Read signal sources', fields=[],
                description='Read every available source once: Home Assistant entities, Matter Wi-Fi '
                            'diagnostics, and a supported local device API.'))
        if not device_id:
            operations.append(dict(
                id='access_points', name='Scan access points',
                fields=[dict(name='interface', label='Wireless interface (optional)', kind='text',
                             placeholder='wlan0')],
                description='Use the Home Assistant Wi-Fi adapter. Requires a wireless adapter and the '
                            'Supervisor manager role, which is not requested by default.',
                impact='Scanning can briefly interrupt the Home Assistant Wi-Fi connection.'))
        return dict(source='Built-in diagnostics', operations=operations,
                    note='Each operation runs only when you send it.' if operations else
                    'No network address or signal source is available for this device.')

    async def execute(self, device_id, operation, parameters, timeout, config):
        offered = await self.catalog(device_id, False, config)
        definition = next((o for o in offered['operations'] if o['id'] == operation), None)
        if definition is None:
            raise ValueError('This operation is not available')
        values = {}
        for item in definition['fields']:
            value = parameters.get(item['name'], item.get('default'))
            if item['kind'] == 'number':
                value = number(value)
                if value is None or int(value) != value or not item['minimum'] <= value <= item['maximum']:
                    raise ValueError(f"{item['label']} must be {item['minimum']}-{item['maximum']}")
                value = int(value)
            elif item['kind'] == 'choice' and value not in [option[0] for option in item['options']]:
                raise ValueError('Select a valid value for '+item['label'])
            values[item['name']] = value
        if operation == 'access_points':
            return await self.scan_access_points(str(values['interface'] or ''))
        device = None
        if device_id:
            device = next(d for d in await self.discover(config) if d['id'] == device_id)
            if operation == 'radio':
                observation = Observation('passive')
                await self.diagnostics(device, {**config, 'timeout': timeout, 'ha_signal': True,
                                                'matter_diagnostics': True, 'device_api': True},
                                       observation, matter_done=False)
                return dict(links=observation.links, values=observation.values, raw=observation.raw)
        host = device['host'] if device else host_name(values['host'])
        if operation == 'ping':
            if (values['count']-1)*values['spacing_ms']/1000+.2 > timeout:
                raise ValueError('The ICMP burst does not fit in the timeout')
            return await network_probes.ping(
                host, values['count'], values['spacing_ms'], values['size'], timeout)
        if operation == 'dns':
            _, addresses, elapsed = await network_probes.resolve(host, timeout)
            return dict(host=host, addresses=addresses, elapsed_ms=elapsed)
        if operation == 'http':
            url = f"{values['scheme']}://{url_host(host)}:{values['port']}{http_path(str(values['path']))}"
            return dict(url=url, **await network_probes.http_get(
                url, timeout, values['max_kib']*1024, config['http_verify_tls']))
        attempts = []
        for _ in range(values['count']):
            try:
                attempts.append(dict(ok=True, **await network_probes.tcp_connect(
                    host, values['port'], timeout)))
            except (OSError, TimeoutError) as error:
                attempts.append(dict(ok=False, error=str(error) or type(error).__name__))
        times = [a['connect_ms'] for a in attempts if a['ok']]
        return dict(attempts=attempts, successful=len(times), failed=len(attempts)-len(times),
                    mean_ms=sum(times)/len(times) if times else None)

    async def scan_access_points(self, name):
        if name and not re.fullmatch(r'[A-Za-z0-9_.-]{1,15}', name):
            raise ValueError('Invalid interface name')
        try:
            if not name:
                name = next((i['interface'] for i in await self.interfaces()
                             if i.get('type') == 'wireless'), None)
            if not name:
                raise ValueError('The Home Assistant host has no wireless interface')
            data = await self.ha.supervisor(f'/network/interface/{name}/accesspoints', timeout=60)
        except HAError as error:
            if error.code == 'forbidden':
                raise ValueError(
                    'This scan requires hassio_role: manager in config.yaml. That role also allows the '
                    'app to manage other apps, the host, and backups, so it is not enabled by '
                    'default.') from None
            raise
        points = []
        for point in data.get('accesspoints') or []:
            band, channel = wifi_channel(point.get('frequency') or 0)
            points.append(dict(ssid=point.get('ssid'), bssid=point.get('mac'), band=band,
                               channel=channel, frequency_mhz=point.get('frequency'),
                               signal_percent=point.get('signal')))
        self.access_points = sorted(points, key=lambda p: -(p['signal_percent'] or 0))
        return dict(interface=name, access_points=self.access_points)
