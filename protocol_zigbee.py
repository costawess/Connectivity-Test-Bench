"""Zigbee through ZHA or Zigbee2MQTT. Network keys never leave the controller integration."""
import asyncio
import json
import re
import struct
import time
import uuid

from ha_client import HAError, HAUnavailable
from protocol_core import (ACTIVE, Definition, Driver, InfrastructureError, Observation,
                           counter_delta, metric, number, request_metrics, setting)

Z2M_PROBE_VERSION = (2, 7, 0)  # First release with the raw action used for correlated reads.
BASIC_CLUSTER = 0
ZCL_VERSION = 0
LAST_HOP = 'Coordinator (last hop)'
RELATIONSHIPS = {0: 'Parent', 1: 'Child', 2: 'Sibling', 3: 'None', 4: 'Previous child'}


def topic_name(value):
    if not value or not value.isprintable() or re.search(r'[#+\s]', value) \
            or value.startswith('/') or value.endswith('/'):
        raise ValueError('The Zigbee2MQTT base topic cannot contain spaces, wildcards, or outer slashes')
    return value


def version_tuple(text):
    match = re.match(r'(\d+)\.(\d+)\.(\d+)', str(text or ''))
    return tuple(int(part) for part in match.groups()) if match else None


def valid_lqi(value):
    value = number(value)
    return value if value is not None and 0 <= value <= 255 else None


def valid_rssi(value):
    value = number(value)
    return value if value is not None and -127 < value < 20 else None


def metrics():
    result = {}

    def add(key, label, unit, group, text, kind='measured', **options):
        result.update(metric(key, label, unit, group, text, kind, **options))

    hop = ('Measured by the coordinator for the last frame received from this device. If the device '
           'uses a router, it describes the final hop from that router, not the link of the device.')
    add('last_rssi', 'Coordinator RSSI (last hop)', 'dBm', 'radio',
        hop+' ZHA provides it when the radio supports it. Zigbee2MQTT does not provide RSSI.',
        link='last_rssi')
    add('link_quality', 'Coordinator LQI (last hop)', '0-255', 'radio',
        hop+' The LQI scale depends on the radio manufacturer. Compare values only with the same '
        'coordinator. This is not the Thread 0-3 link quality.', link='lqi')
    add('neighbor_lqi', 'Neighbor table LQI', '0-255', 'topology',
        'LQI values in the latest neighbor tables. Update them with a topology scan. The table can be '
        'older than this sample.')
    add('new_frame', 'New frame since the previous diagnostics', '', 'reception',
        'ZHA: the last-seen time changed. Zigbee2MQTT: a device message arrived. A successful probe '
        'also creates a frame.', 'derived')
    add('frame_activity', 'Diagnostics with a new frame', '%', 'reception',
        'Percentage of diagnostics with a new frame. It depends on reporting settings and is not a '
        'packet delivery ratio.', stat=('percent', 'new_frame'))
    add('messages', 'Messages in the sampling interval', 'messages', 'reception',
        'Zigbee2MQTT device messages received by this app. One Zigbee frame can create zero or more '
        'messages.', plot=True)
    add('messages_total', 'Total messages', 'messages', 'reception',
        'Sum of Zigbee2MQTT device messages. It is not a packet count.', stat=('sum', 'messages'))
    add('last_seen', 'Last seen', '', 'reception',
        'Reported by the integration and shown unchanged. ZHA times have no time zone, so this app '
        'does not calculate an age from them.')
    add('controller_available', 'Integration availability', '', 'reception',
        'Availability reported by ZHA or Zigbee2MQTT. It uses the integration timeouts and is '
        'independent of the probes. Zigbee2MQTT requires its availability feature.')
    health = ('From the Zigbee2MQTT health report, which is updated about every 10 minutes by default. '
              'Requires Zigbee2MQTT 2.5 or later.')
    add('health_messages', 'Frames counted by Zigbee2MQTT', 'frames', 'reception', health)
    add('health_rate', 'Frame rate counted by Zigbee2MQTT', 'frames/s', 'reception', health, 'derived')
    add('leave_count', 'Network leaves', 'leaves', 'topology', health)
    add('address_changes', 'Network address changes counted by Zigbee2MQTT', 'changes', 'topology', health)
    add('network_address', 'Network address', '', 'topology',
        '16-bit address in this network. It can change after the device rejoins.')
    add('rejoins', 'Observed network address changes', 'changes', 'topology',
        'Changes observed during this run. They can indicate a rejoin, but a device can rejoin without '
        'changing its address.', stat=('sum', 'address_changed'))
    add('device_role', 'Zigbee device type', '', 'topology',
        'Coordinator, Router, or EndDevice, as reported by the integration.')
    add('neighbor_count', 'Reported neighbors', 'neighbors', 'topology',
        'Entries in the neighbor table of this device. End devices normally do not have one.', plot=True)
    add('neighbor_table', 'Neighbor table', '', 'topology',
        'Latest neighbor table. ZHA keeps its latest scan. Zigbee2MQTT requires a network map scan '
        'from this app.')
    add('route_table', 'Route table', '', 'topology',
        'Latest route table. It shows the known next hops, not the route of a specific frame.')
    add('parent', 'Reported parent', '', 'topology',
        'Set only when a neighbor table explicitly reports a parent or child relationship. '
        'It is never inferred from LQI.')

    external = 'requires_external_instrumentation'
    for key, label, unit, group, reason in [
            ('per', 'Packet error rate', '%', 'radio',
             'Requires matched packet counters at both ends, or a sniffer.'),
            ('noise_floor', 'Noise floor', 'dBm', 'radio', 'Requires radio or spectrum instrumentation.'),
            ('snr', 'Signal-to-noise ratio', 'dB', 'radio',
             'Requires simultaneous signal and noise measurements at the same receiver.'),
            ('device_rssi', 'RSSI measured by the device', 'dBm', 'radio',
             'The standard Diagnostics cluster has LastMessageRSSI, but few devices support it. Use '
             'Read attribute on cluster 0x0B05 in Device commands.'),
            ('mac_retries', 'MAC retries', 'frames', 'radio',
             'Requires coordinator firmware counters or a sniffer. ZHA and Zigbee2MQTT do not report '
             'them for each device through these interfaces.'),
            ('hop_count', 'Hops to the coordinator', 'hops', 'topology',
             'Requires the route of each frame. A neighbor or route table does not prove that route.'),
            ('wake_interval', 'Device wake interval', 's', 'reception',
             'Requires device power instrumentation or a sniffer that captures data polls.')]:
        add(key, label, unit, group, reason, unavailable=(external, reason))
    result.update(request_metrics('remote reads of the Zigbee Basic cluster'))
    return result


METRICS = metrics()
REQUESTS = ['requests', 'successful', 'failed', 'success_rate', 'timeout_rate', 'availability',
            'read_duration', 'mean_latency', 'p95', 'actual_interval']
RADIO = ['last_rssi', 'link_quality', 'new_frame', 'frame_activity']
PASSIVE = RADIO+['messages', 'messages_total', 'last_seen', 'controller_available', 'health_messages',
                 'health_rate']
TOPOLOGY = [key for key, item in METRICS.items()
            if item['group'] == 'topology' and not item['unavailable']]

DEFINITION = Definition(
    'zigbee', 'Zigbee',
    {'radio': 'Radio Performance', 'reception': 'Frame Reception',
     'reliability': 'Communication Reliability', 'timing': 'Timing Performance',
     'topology': 'Network and Topology Stability'},
    METRICS, RADIO+REQUESTS+['controller_available', 'device_role', 'network_address', 'rejoins'],
    {'Custom Experiment': {},
     'Distance and Range Test': {'metrics': RADIO+REQUESTS},
     'Communication Reliability Test': {
         'metrics': [key for key, item in METRICS.items() if item['group'] == 'reliability']},
     'Latency and Jitter Test': {
         'metrics': [key for key, item in METRICS.items() if item['group'] == 'timing']},
     'Mesh Stability Test': {'metrics': TOPOLOGY+RADIO, 'radio_interval': 10.0},
     'Battery Device Monitoring': {'active_probe': False, 'interval': 5.0, 'metrics': PASSIVE},
     'Full Characterization': {'metrics': list(METRICS)}},
    settings={
        'active_probe': setting(
            'acquisition', 'Active Zigbee reads',
            'Read ZCLVersion from the Basic cluster without using a cached value. This checks the path '
            'to the device and back. Battery devices often sleep and time out, so use passive '
            'monitoring for them. Zigbee2MQTT requires version 2.7.0 or later.', 'boolean', True),
        'passive': setting(
            'acquisition', 'Passive diagnostics',
            'Use values already known by ZHA, or listen to Zigbee2MQTT device topics through the Home '
            'Assistant MQTT integration. This does not create Zigbee traffic.', 'boolean', True),
        'z2m_topic': setting('acquisition', 'Zigbee2MQTT base topic',
                             'Must match base_topic in Zigbee2MQTT. After changing it, refresh the '
                             'device list.', 'text', 'zigbee2mqtt', maximum=200, validator=topic_name)},
    conditions=[('coordinator', 'Coordinator model and antenna', 'text'),
                ('routers', 'Number of nearby routers', 'number'),
                ('zigbee_channel', 'Recorded Zigbee channel', 'number')],
    introduction='ZHA and Zigbee2MQTT links, remote reads, frame activity, and reported mesh topology.')


class Zigbee2MQTT:
    """Zigbee2MQTT through the Home Assistant MQTT integration. No MQTT password is needed."""

    def __init__(self, ha):
        self.ha, self.base, self.subscriptions, self.lock = ha, None, [], asyncio.Lock()
        self.device_subscriptions = []
        self.reset()

    def reset(self):
        self.info, self.devices, self.online, self.health = {}, {}, None, {}
        self.topology, self.pending, self.messages, self.availability = None, {}, {}, {}

    def on_message(self, event):
        topic, payload = event.get('topic', ''), event.get('payload', '')
        name = topic.removeprefix(f'{self.base}/')
        try:
            data = json.loads(payload)
        except ValueError:
            data = payload
        if name == 'bridge/state':
            self.online = (data.get('state') if isinstance(data, dict) else data) == 'online'
        elif name == 'bridge/devices' and isinstance(data, list):
            self.devices = {d['ieee_address']: d for d in data
                            if isinstance(d, dict) and d.get('ieee_address')}
        elif name == 'bridge/health' and isinstance(data, dict):
            self.health = data.get('devices') or {}
        elif name == 'bridge/info' and isinstance(data, dict):
            # bridge/info also contains the full configuration. Keep only network identification.
            network, coordinator = data.get('network') or {}, data.get('coordinator') or {}
            self.info = dict(
                version=data.get('version'), channel=network.get('channel'),
                pan_id=network.get('pan_id'), extended_pan_id=network.get('extended_pan_id'),
                coordinator=coordinator.get('ieee_address'), coordinator_type=coordinator.get('type'))
        elif name.startswith('bridge/response/') and isinstance(data, dict):
            future = self.pending.pop(data.get('transaction'), None)
            if future and not future.done():
                future.set_result(data)

    def on_device(self, ieee):
        def handle(event):
            # A retained message is an old state that the broker repeats after subscribing.
            if event.get('retain'):
                return
            try:
                data = json.loads(event.get('payload', ''))
            except ValueError:
                return
            if isinstance(data, dict):
                window = self.messages.setdefault(ieee, [])
                window.append(dict(time=time.time(), lqi=valid_lqi(data.get('linkquality')),
                                   last_seen=data.get('last_seen')))
                del window[:-1000]
        return handle

    def on_availability(self, ieee):
        def handle(event):
            payload = event.get('payload', '')
            try:
                data = json.loads(payload)
                payload = data.get('state') if isinstance(data, dict) else payload
            except ValueError:
                pass
            self.availability[ieee] = {'online': True, 'offline': False}.get(payload)
        return handle

    async def ensure(self, base):
        async with self.lock:
            if self.base != base:
                await self._close()
                self.reset()
                self.base = base
            if not self.subscriptions:
                opened = []
                try:
                    for name in ('state', 'info', 'devices', 'health', 'response/#'):
                        opened.append(await self.ha.subscribe(
                            'mqtt/subscribe', self.on_message, topic=f'{base}/bridge/{name}'))
                except BaseException:
                    for subscription in opened:
                        await subscription.close()
                    raise
                self.subscriptions = opened
        for _ in range(20):  # Retained bridge messages arrive shortly after subscribing.
            if self.devices and self.info:
                return True
            await asyncio.sleep(.1)
        return bool(self.devices)

    async def watch(self, devices):
        await self.unwatch()
        self.messages, self.availability = {}, {}
        for device in devices:
            topic, ieee = f"{self.base}/{device['friendly_name']}", device['ieee']
            self.device_subscriptions.append(await self.ha.subscribe(
                'mqtt/subscribe', self.on_device(ieee), topic=topic))
            self.device_subscriptions.append(await self.ha.subscribe(
                'mqtt/subscribe', self.on_availability(ieee), topic=topic+'/availability'))

    async def unwatch(self):
        opened, self.device_subscriptions = self.device_subscriptions, []
        for subscription in opened:
            await subscription.close()

    async def _close(self):
        await self.unwatch()
        opened, self.subscriptions = self.subscriptions, []
        for subscription in opened:
            await subscription.close()

    async def close(self):
        async with self.lock:
            await self._close()

    async def publish(self, topic, payload):
        await self.ha.call('call_service', domain='mqtt', service='publish', service_data=dict(
            topic=f'{self.base}/{topic}', payload=json.dumps(payload), qos=0, retain=False))

    async def request(self, name, payload, timeout):
        if self.online is False:
            raise InfrastructureError('Zigbee2MQTT is offline')
        transaction = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[transaction] = future
        try:
            await self.publish('bridge/request/'+name, {**payload, 'transaction': transaction})
            async with asyncio.timeout(timeout):
                response = await future
        except TimeoutError:
            # Zigbee2MQTT reports its own device timeouts. Silence is therefore not a device result.
            raise InfrastructureError(
                f'Zigbee2MQTT did not answer the request within {timeout:g} s') from None
        finally:
            self.pending.pop(transaction, None)
        if response.get('status') != 'ok':
            raise HAError(str(response.get('error') or 'Zigbee2MQTT rejected the request'))
        return response.get('data')

    @property
    def supports_probe(self):
        version = version_tuple(self.info.get('version'))
        return version is not None and version >= Z2M_PROBE_VERSION

    async def read(self, device, endpoint, cluster, attribute, timeout):
        """Send one ZCL read. Unlike a /set read, this does not change the published device state."""
        current = self.devices.get(device['ieee']) or {}
        return await self.request('action', {'action': 'raw', 'params': {
            'ieee_address': device['ieee'],
            'network_address': current.get('network_address', device['network_address']),
            'dst_endpoint': endpoint, 'cluster_key': cluster, 'timeout': round(timeout*1000),
            'zcl': {'frame_type': 0, 'direction': 0, 'disable_default_response': True,
                    'command_key': 'read', 'payload': [{'attrId': attribute}]}}}, timeout+3)


def decode_value(data_type, data):
    """Decode common ZCL types. Other types stay in hexadecimal instead of being guessed."""
    if data_type == 0x10 and len(data) == 1:
        return {0: False, 1: True}.get(data[0])
    for first, signed in [(0x18, False), (0x20, False), (0x28, True)]:
        size = data_type-first+1
        if 1 <= size <= 8 and len(data) == size:
            return int.from_bytes(data, 'little', signed=signed)
    if data_type in (0x30, 0x31) and len(data) == data_type-0x2F:
        return int.from_bytes(data, 'little')
    if data_type in (0x39, 0x3A) and len(data) == (4 if data_type == 0x39 else 8):
        return number(struct.unpack('<f' if data_type == 0x39 else '<d', data)[0])
    if data_type == 0x42 and data and data[0] != 0xFF and len(data) == data[0]+1:
        return data[1:].decode('utf-8', 'replace')
    return None


def decode_read_response(response):
    """Decode the single-attribute ZCL frame returned by the Zigbee2MQTT raw action."""
    frame = response.get('data') if isinstance(response, dict) else None
    if isinstance(frame, dict):  # Node.js represents a Buffer as {"type": "Buffer", "data": [...]}.
        frame = frame.get('data')
    try:
        frame = bytes(frame)
        header = 5 if frame[0] & 0x04 else 3  # Manufacturer-specific frames have two extra bytes.
        command, payload = frame[header-1], frame[header:]
        if command == 0x0B:
            raise HAError(f'The device rejected the read with ZCL status 0x{payload[1]:02X}')
        if command != 0x01:
            raise HAError(f'Unexpected ZCL response command 0x{command:02X}')
        if payload[2]:
            raise HAError(f'The device returned ZCL status 0x{payload[2]:02X} for this attribute')
        return dict(attribute=int.from_bytes(payload[:2], 'little'), data_type=f'0x{payload[3]:02X}',
                    value=decode_value(payload[3], payload[4:]), hex=payload[4:].hex(),
                    response_lqi=valid_lqi(response.get('linkquality')))
    except (TypeError, ValueError, IndexError):
        raise HAError('Zigbee2MQTT did not return a valid ZCL read response') from None


class ZigbeeDriver(Driver):
    definition = DEFINITION

    def __init__(self, ha):
        self.ha, self.z2m = ha, Zigbee2MQTT(ha)
        self.zha_devices, self.zha_network, self.previous = {}, {}, {}
        self.backends = {'zha': ('unsupported', 'Not checked'), 'z2m': ('unsupported', 'Not checked')}

    # Inventory ------------------------------------------------------------------------

    async def refresh_zha(self):
        try:
            devices = await self.ha.call('zha/devices', timeout=20)
            self.zha_devices = {d['ieee']: d for d in devices}
            self.backends['zha'] = ('supported', 'Zigbee Home Automation')
        except HAError as error:
            self.zha_devices = {}
            self.backends['zha'] = ('unsupported', 'ZHA is not set up in Home Assistant.') \
                if error.code == 'unknown_command' else ('temporarily_unavailable', str(error))

    async def refresh_z2m(self, base):
        try:
            found = await self.z2m.ensure(base)
            self.backends['z2m'] = ('supported', 'Zigbee2MQTT through the Home Assistant MQTT integration') \
                if found else ('unsupported', f'No Zigbee2MQTT device list was received on topic {base}.')
        except HAError as error:
            self.backends['z2m'] = ('unsupported', 'The MQTT integration is not set up in Home Assistant.') \
                if error.code == 'unknown_command' else ('temporarily_unavailable', str(error))

    async def discover(self, config):
        await asyncio.gather(self.refresh_zha(), self.refresh_z2m(config['z2m_topic']))
        if all(status == 'temporarily_unavailable' for status, _ in self.backends.values()):
            raise RuntimeError(' | '.join(reason for _, reason in self.backends.values()))
        registry, areas = [], {}
        try:
            registry, _, areas = await self.ha.registries()
        except HAError:
            pass
        by_identifier = {str(parts[1]): device for device in registry
                         for parts in device.get('identifiers', []) if len(parts) == 2
                         and parts[0] == 'mqtt'}
        result = []
        for ieee, d in self.zha_devices.items():
            if d.get('active_coordinator'):
                continue
            result.append(dict(
                id='zha:'+ieee, backend='zha', ieee=ieee, name=d.get('user_given_name') or d.get('name'),
                area=areas.get(d.get('area_id')), manufacturer=d.get('manufacturer'),
                model=d.get('model'), power_source=d.get('power_source'), role=d.get('device_type'),
                network_address=d.get('nwk'), available=d.get('available'),
                ha_device_id=d.get('device_reg_id')))
        for ieee, d in self.z2m.devices.items():
            if d.get('type') == 'Coordinator' or d.get('disabled'):
                continue
            known = by_identifier.get('zigbee2mqtt_'+ieee, {})
            definition = d.get('definition') or {}
            result.append(dict(
                id='z2m:'+ieee, backend='z2m', ieee=ieee, friendly_name=d['friendly_name'],
                name=known.get('name_by_user') or d['friendly_name'], area=areas.get(known.get('area_id')),
                manufacturer=definition.get('vendor') or d.get('manufacturer'),
                model=definition.get('model') or d.get('model_id'), power_source=d.get('power_source'),
                role=d.get('type'), network_address=d.get('network_address'),
                basic_endpoint=self.basic_endpoint(d), ha_device_id=known.get('id'),
                available=self.z2m.online))
        for d in result:
            d['summary'] = ' | '.join(str(part) for part in (
                'ZHA' if d['backend'] == 'zha' else 'Zigbee2MQTT', d['ieee'], d['role'],
                d['power_source'], 'Unavailable' if d['available'] is False else None) if part)
        return sorted(result, key=lambda d: (d['name'] or '').lower())

    @staticmethod
    def basic_endpoint(device):
        for endpoint, item in sorted((device.get('endpoints') or {}).items(), key=lambda e: int(e[0])):
            if 'genBasic' in ((item.get('clusters') or {}).get('input') or []):
                return int(endpoint)
        return None

    async def zha_basic_endpoint(self, ieee):
        clusters = await self.ha.call('zha/devices/clusters', ieee=ieee)
        return next((c['endpoint_id'] for c in clusters
                     if c.get('id') == BASIC_CLUSTER and c.get('type') == 'in'), None)

    async def prepare(self, devices, config):
        if not config['active_probe'] and not config['passive']:
            raise ValueError('Enable active reads or passive diagnostics')
        self.previous = {}
        z2m = [d for d in devices if d['backend'] == 'z2m']
        for device in devices if config['active_probe'] else []:
            if device['backend'] == 'zha':
                device['basic_endpoint'] = await self.zha_basic_endpoint(device['ieee'])
            elif not self.z2m.supports_probe:
                raise ValueError(
                    f"{device['name']}: active reads require Zigbee2MQTT 2.7.0 or later (detected "
                    f"{self.z2m.info.get('version') or 'unknown'}). Update it or turn off active reads.")
            if device['basic_endpoint'] is None:
                raise ValueError(f"{device['name']}: no Basic cluster was found. Turn off active reads "
                                 'or remove this device.')
        if z2m and config['passive']:
            await self.z2m.watch(z2m)

    def resumed(self):
        self.z2m.messages.clear()

    async def release(self):
        await self.z2m.unwatch()

    async def close(self):
        await self.z2m.close()

    # Acquisition ------------------------------------------------------------------------

    async def probe(self, device, timeout):
        if device['backend'] == 'zha':
            value = await self.ha.call(
                'zha/devices/clusters/attributes/value', timeout=timeout, ieee=device['ieee'],
                endpoint_id=device['basic_endpoint'], cluster_id=BASIC_CLUSTER, cluster_type='in',
                attribute=ZCL_VERSION)
            if value in (None, 'None'):
                raise HAError('ZHA did not return an attribute value. It does not report whether the '
                              'device answered.')
            return value
        return decode_read_response(await self.z2m.read(
            device, device['basic_endpoint'], 'genBasic', ZCL_VERSION, timeout))

    async def observe(self, device, config, diagnostics):
        observation = Observation('passive', device['backend'])
        if config['active_probe']:
            observation.source, observation.probe = ACTIVE, device['backend']+'_basic_read'
            started = time.monotonic()
            try:
                result = await self.probe(device, config['timeout'])
                observation.elapsed_ms = (time.monotonic()-started)*1000
                observation.raw['read_result'] = result
                # Zigbee2MQTT also reports the LQI of this response frame.
                if isinstance(result, dict) and result['response_lqi'] is not None:
                    observation.links.append(dict(
                        neighbor=LAST_HOP, last_rssi=None, lqi=result['response_lqi']))
                    observation.freshness = 'fresh'
            except (HAError, HAUnavailable, InfrastructureError) as error:
                observation.fail(error, (time.monotonic()-started)*1000)
        if config['passive']:
            try:
                if device['backend'] == 'z2m':
                    self.passive_z2m(device, observation)
                elif diagnostics or not config['active_probe']:
                    await self.passive_zha(device, config, observation)
            except (HAError, HAUnavailable) as error:
                if observation.source == ACTIVE:
                    observation.raw['diagnostics_error'] = str(error)
                else:
                    # Passive diagnostics only contact Home Assistant, not the device.
                    observation.fail(InfrastructureError(str(error)))
        return observation

    def remember(self, device, key, value):
        """Return whether a known value changed. The first value is never a change."""
        state = self.previous.setdefault(device['id'], {})
        known, previous = key in state, state.get(key)
        state[key] = value
        return known and previous != value

    def passive_z2m(self, device, observation):
        ieee, values = device['ieee'], observation.values
        if not self.ha.connected or self.z2m.online is False:
            raise HAUnavailable('Zigbee2MQTT or the Home Assistant MQTT stream is unavailable')
        messages = self.z2m.messages.pop(ieee, [])
        values.update(messages=len(messages), new_frame=bool(messages),
                      controller_available=self.z2m.availability.get(ieee))
        levels = [message['lqi'] for message in messages if message['lqi'] is not None]
        if levels and not observation.links:
            observation.links.append(dict(neighbor=LAST_HOP, last_rssi=None, lqi=levels[-1]))
        if messages:
            values['last_seen'] = messages[-1]['last_seen']
        observation.freshness = 'fresh' if messages or observation.links else 'no_new_report'
        health = self.z2m.health.get(ieee) or {}
        for key, source in [('health_messages', 'messages'), ('health_rate', 'messages_per_sec'),
                            ('leave_count', 'leave_count'),
                            ('address_changes', 'network_address_changes')]:
            if source in health:
                values[key] = health[source]
        current = self.z2m.devices.get(ieee) or {}
        self.network_values(device, current.get('network_address'), current.get('type'), values)
        if self.z2m.topology:
            self.topology_values(ieee, values, self.z2m_neighbors(ieee), self.z2m_edges())

    async def passive_zha(self, device, config, observation):
        info, values = await self.ha.call('zha/device', timeout=10, ieee=device['ieee']), \
            observation.values
        if not info:
            raise HAError('The device is missing from ZHA')
        self.zha_devices[device['ieee']] = info
        changed = self.remember(device, 'last_seen', info.get('last_seen'))
        known_baseline = 'seen_once' in self.previous[device['id']]
        self.previous[device['id']]['seen_once'] = True
        if known_baseline:
            values['new_frame'] = changed
        values.update(last_seen=info.get('last_seen'), controller_available=info.get('available'))
        rssi, lqi = valid_rssi(info.get('rssi')), valid_lqi(info.get('lqi'))
        # Keep an unchanged reading out of the chart because no new frame supports it.
        if (changed or not known_baseline) and (rssi is not None or lqi is not None):
            observation.links.append(dict(neighbor=LAST_HOP, last_rssi=rssi, lqi=lqi))
        observation.freshness = 'fresh' if changed else 'cached' if not known_baseline \
            else 'no_new_report'
        self.network_values(device, info.get('nwk'), info.get('device_type'), values)
        if info.get('routes'):
            values['route_table'] = info['routes']
        self.topology_values(device['ieee'], values, self.zha_neighbors(info), self.zha_edges())

    def network_values(self, device, address, role, values):
        if address is not None:
            # Both integrations use numbers, but older ZHA versions can return text.
            values['network_address'] = f'0x{address:04X}' if type(address) is int else str(address)
            values['address_changed'] = self.remember(device, 'address', address)
        if role:
            values['device_role'] = role

    @staticmethod
    def topology_values(ieee, values, neighbors, edges):
        if neighbors:
            values.update(neighbor_table=neighbors, neighbor_count=len(neighbors),
                          neighbor_lqi=[dict(link=n['ieee'], value=n['lqi']) for n in neighbors])
        for neighbor in neighbors:
            if neighbor['relationship'] == 'Parent':
                values['parent'] = neighbor['ieee']
        for edge in edges:
            if edge['relationship'] == 'Child' and edge['neighbor'] == ieee:
                values['parent'] = edge['device']

    @staticmethod
    def zha_neighbors(info):
        return [dict(ieee=n.get('ieee'), relationship=n.get('relationship'),
                     lqi=valid_lqi(n.get('lqi')), depth=number(n.get('depth')))
                for n in info.get('neighbors') or []]

    def z2m_neighbors(self, ieee):
        return [dict(ieee=edge['neighbor'], relationship=edge['relationship'], lqi=edge['lqi'],
                     depth=edge['depth']) for edge in self.z2m_edges() if edge['device'] == ieee]

    def zha_edges(self):
        return [dict(device=ieee, neighbor=n['ieee'], relationship=n['relationship'], lqi=n['lqi'],
                     depth=n['depth'])
                for ieee, info in self.zha_devices.items() for n in self.zha_neighbors(info)]

    def z2m_edges(self):
        # In a Zigbee2MQTT link, "target" owns the table and "source" is its neighbor.
        return [dict(device=link['target']['ieeeAddr'], neighbor=link['source']['ieeeAddr'],
                     relationship=RELATIONSHIPS.get(link.get('relationship'), 'Unknown'),
                     lqi=valid_lqi(link.get('lqi', link.get('linkquality'))), depth=link.get('depth'))
                for link in (self.z2m.topology or {}).get('links', [])]

    def capabilities(self, device, config):
        zha = device['backend'] == 'zha'
        status, reason = self.backends[device['backend']]
        source = 'ZHA' if zha else 'Zigbee2MQTT'
        result = {}
        only_z2m = ('messages', 'messages_total', 'health_messages', 'health_rate', 'leave_count',
                    'address_changes')
        for key, item in METRICS.items():
            if item['group'] in ('reliability', 'timing'):
                if key in ('actual_interval', 'scheduling_delay'):
                    continue
                state = (status, item['explanation'])
                if not config['active_probe']:
                    state = ('unsupported', 'Enable active Zigbee reads.')
                elif not zha and not self.z2m.supports_probe:
                    state = ('unsupported', 'Active reads require Zigbee2MQTT 2.7.0 or later.')
            elif not config['passive'] and not (key == 'link_quality' and not zha
                                                and config['active_probe']):
                state = ('unsupported', 'Enable passive diagnostics.')
            elif zha and key in only_z2m:
                state = ('unsupported', 'ZHA does not provide this value.')
            elif not zha and key in ('last_rssi', 'route_table'):
                state = ('unsupported', 'Zigbee2MQTT does not provide this value.')
            else:
                state = (status, item['explanation'] if status == 'supported' else reason)
            result[key] = (*state, source)
        return result

    # Network view and manual operations ---------------------------------------------------

    async def read_zha_network(self):
        data = await self.ha.call('zha/network/settings')
        network = (data.get('settings') or {}).get('network_info') or {}
        node = (data.get('settings') or {}).get('node_info') or {}
        # The backup contains network, trust center, and device keys. Copy only these fields.
        self.zha_network = dict(
            radio_type=data.get('radio_type'), channel=network.get('channel'),
            pan_id=network.get('pan_id'), extended_pan_id=network.get('extended_pan_id'),
            network_update_id=network.get('nwk_update_id'), tx_power=network.get('tx_power'),
            coordinator=node.get('ieee'), coordinator_model=node.get('model'),
            coordinator_version=node.get('version'))
        return self.zha_network

    async def channels(self, config):
        """Channels for the 2.4 GHz overview."""
        result = []
        try:
            await self.discover(config)
            if self.backends['zha'][0] == 'supported':
                result.append(('Zigbee (ZHA)', (await self.read_zha_network()).get('channel')))
        except (HAError, HAUnavailable, RuntimeError):
            pass
        if self.z2m.info.get('channel'):
            result.append(('Zigbee (Zigbee2MQTT)', self.z2m.info['channel']))
        return result

    async def environment(self, config):
        try:
            await self.discover(config)
        except (HAUnavailable, RuntimeError) as error:
            return [dict(title='Zigbee', status='temporarily_unavailable', reason=str(error))]
        sections = []
        for backend, title in [('zha', 'ZHA network'), ('z2m', 'Zigbee2MQTT network')]:
            status, reason = self.backends[backend]
            facts = []
            if status == 'supported':
                try:
                    details = await self.read_zha_network() if backend == 'zha' else self.z2m.info
                    facts = [[key.replace('_', ' ').capitalize(), value]
                             for key, value in details.items() if value is not None]
                except HAError as error:
                    status, reason = 'temporarily_unavailable', str(error)
            sections.append(dict(title=title, status=status, reason=reason, facts=facts))
        names = {ieee: d.get('user_given_name') or d.get('name') for ieee, d in self.zha_devices.items()}
        names.update({ieee: d['friendly_name'] for ieee, d in self.z2m.devices.items()})
        edges = self.zha_edges()+self.z2m_edges()
        sections.append(dict(
            title='Reported topology', status='supported' if edges else 'unsupported',
            reason='Links from the latest neighbor tables. They can be old and do not show the route '
                   'of each frame.' if edges else
                   'No neighbor tables are available. Run a topology scan in Device commands.',
            edges=[[names.get(e['device'], e['device']), names.get(e['neighbor'], e['neighbor']),
                    e['relationship'], e['lqi']] for e in edges[:400]],
            columns=['Device', 'Neighbor', 'Relationship', 'LQI', 'Depth'],
            rows=[[names.get(e['device'], e['device']), names.get(e['neighbor'], e['neighbor']),
                   e['relationship'], e['lqi'], e['depth']] for e in edges[:400]]))
        return sections

    async def device(self, device_id, config):
        device = next((d for d in await self.discover(config) if d['id'] == device_id), None)
        if device is None:
            raise ValueError('Device not found')
        return device

    async def catalog(self, device_id, live, config):
        if not device_id:
            await self.discover(config)
            return dict(source='network', note='Network operations', operations=self.network_operations())
        device = await self.device(device_id, config)
        if device['backend'] == 'z2m':
            return self.z2m_catalog(device)
        return await self.zha_catalog(device)

    def network_operations(self):
        traffic = 'This creates traffic on the whole network and can temporarily affect experiments.'
        operations = []
        if self.backends['zha'][0] == 'supported':
            operations.append(dict(
                id='scan_zha', name='Scan ZHA topology', fields=[], impact=traffic,
                description='Ask ZHA to update neighbor and route tables. ZHA runs the scan in the '
                            'background and does not report when it finishes. Refresh the network '
                            'status after a few minutes.'))
        if self.backends['z2m'][0] == 'supported':
            operations += [
                dict(id='scan_z2m', name='Scan Zigbee2MQTT network map', impact=traffic,
                     description='Ask every router for its neighbor table and wait up to 10 minutes. '
                                 'The result is also used in the network status.',
                     fields=[dict(name='routes', label='Include route tables', kind='boolean',
                                  default=False)]),
                dict(id='z2m_health', name='Zigbee2MQTT health check', fields=[],
                     description='Check whether Zigbee2MQTT is healthy.'),
                dict(id='z2m_coordinator', name='Zigbee2MQTT coordinator check', fields=[],
                     description='Look for missing routers. Not every coordinator supports this check.')]
        return operations

    async def zha_catalog(self, device):
        ieee = device['ieee']
        clusters = await self.ha.call('zha/devices/clusters', ieee=ieee)
        options, attributes, commands = [], [], []
        for cluster in clusters:
            target = dict(ieee=ieee, endpoint_id=cluster['endpoint_id'], cluster_id=cluster['id'],
                          cluster_type=cluster['type'])
            parent = f"{cluster['endpoint_id']}/{cluster['id']}/{cluster['type']}"
            options.append([parent, f"Endpoint {cluster['endpoint_id']} | {cluster['name']} "
                                    f"(0x{cluster['id']:04X}) | {cluster['type']}"])
            attributes += [[str(item['id']), f"{item['name']} (0x{item['id']:04X})", parent]
                           for item in await self.ha.call('zha/devices/clusters/attributes', **target) or []]
            commands += [[f"{item['type']}:{item['id']}",
                          f"{item['name']} (0x{item['id']:02X}) | {item['type']}", parent]
                         for item in await self.ha.call('zha/devices/clusters/commands', **target) or []]

        def choice(name, label, values, depends=None):
            return dict(name=name, label=label, kind='choice', options=values, required=True,
                        depends_on=depends)

        cluster = choice('cluster', 'Endpoint / cluster', options)
        attribute = choice('attribute', 'Attribute', attributes, 'cluster')
        return dict(source='ZHA definitions', note=f'{len(clusters)} clusters | {len(attributes)} known '
                    f'attributes | {len(commands)} known commands. Listed items are not guaranteed to be '
                    'supported by the device.', operations=[
            dict(id='read', name='Read attribute', fields=[cluster, attribute],
                 description='Read the value from the device without using the cache.'),
            dict(id='command', name='Send cluster command', fields=[
                cluster, choice('command', 'Command', commands, 'cluster'),
                dict(name='params', label='Command parameters (JSON object)', kind='json', default='{}')],
                description='Send one command through ZHA.',
                impact='Cluster commands can change the device state, settings, or network membership.'),
            dict(id='write', name='Write attribute', fields=[
                cluster, attribute,
                dict(name='value', label='Value', kind='text', required=True)],
                description='Write one attribute through ZHA.',
                impact='Writing can change device settings. Check the device documentation first.')])

    def z2m_catalog(self, device):
        raw = self.z2m.devices[device['ieee']]
        clusters = [[f'{endpoint}/{name}', f'Endpoint {endpoint} | {name}']
                    for endpoint, item in (raw.get('endpoints') or {}).items()
                    for name in (item.get('clusters') or {}).get('input') or []]
        properties = sorted(set(self.properties((raw.get('definition') or {}).get('exposes') or [])))
        listed = 'Known properties: '+', '.join(properties) if properties else 'No known properties.'
        operations = []
        if self.z2m.supports_probe:
            operations.append(dict(
                id='read', name='Read attribute', fields=[
                    dict(name='cluster', label='Endpoint / cluster', kind='choice', options=clusters,
                         required=True),
                    dict(name='attribute', label='Attribute ID', kind='number', default=0, minimum=0,
                         maximum=65535, integer=True, required=True)],
                description='Read the value from the device without changing its published state. '
                            'Manufacturer-specific attributes are not supported.'))
        operations += [
            dict(id='get', name='Request properties (/get)', fields=[
                dict(name='payload', label='JSON payload', kind='json', default='{"state": ""}')],
                description='Publish to the device /get topic. Zigbee2MQTT publishes any response to '
                            'the device topic, so this app confirms only that the request was sent. '+listed),
            dict(id='set', name='Set properties (/set)', fields=[
                dict(name='payload', label='JSON payload', kind='json', default='{}')],
                description='Publish to the device /set topic. This app confirms only that the request '
                            'was sent. '+listed,
                impact='This can change the device state or settings.')]
        return dict(source='Zigbee2MQTT definitions', operations=operations,
                    note=f"{len(clusters)} input clusters | Zigbee2MQTT "
                         f"{self.z2m.info.get('version') or 'unknown version'}")

    @classmethod
    def properties(cls, exposes):
        for item in exposes:
            if isinstance(item, dict):
                if item.get('property'):
                    yield item['property']
                yield from cls.properties(item.get('features') or [])

    async def execute(self, device_id, operation, parameters, timeout, config):
        if not device_id:
            return await self.execute_network(operation, parameters, timeout, config)
        device = await self.device(device_id, config)
        offered = await self.catalog(device_id, False, config)
        definition = next((o for o in offered['operations'] if o['id'] == operation), None)
        if definition is None:
            raise ValueError('This operation is not available for the device')
        # Accept only targets that belong to the selected device and cluster.
        for item in definition['fields']:
            if item['kind'] == 'choice':
                parent = str(parameters.get(item.get('depends_on') or '', ''))
                if not any(option[0] == str(parameters.get(item['name'])) and
                           (len(option) < 3 or option[2] == parent) for option in item['options']):
                    raise ValueError('Select a valid value for '+item['label'])
            elif item['kind'] == 'json' and not isinstance(parameters.get(item['name']), dict):
                raise ValueError(item['label']+' must be a JSON object')
        if device['backend'] == 'z2m':
            if operation == 'read':
                endpoint, cluster = parameters['cluster'].split('/', 1)
                attribute = number(parameters.get('attribute'))
                if attribute is None or int(attribute) != attribute or not 0 <= attribute <= 65535:
                    raise ValueError('Attribute ID must be 0-65535')
                data = await self.z2m.read(device, int(endpoint), cluster, int(attribute), timeout)
                return decode_read_response(data)
            if not parameters['payload']:
                raise ValueError('Enter at least one property')
            topic = f"{device['friendly_name']}/{operation}"
            await self.z2m.publish(topic, parameters['payload'])
            return dict(published=True, topic=f'{self.z2m.base}/{topic}',
                        note='Zigbee2MQTT processes this request separately. The result is not confirmed.')
        endpoint, cluster, kind = parameters['cluster'].split('/')
        target = dict(ieee=device['ieee'], endpoint_id=int(endpoint), cluster_id=int(cluster),
                      cluster_type=kind)
        if operation == 'read':
            value = await self.ha.call('zha/devices/clusters/attributes/value', timeout=timeout,
                                       attribute=int(parameters['attribute']), **target)
            if value in (None, 'None'):
                raise HAError('ZHA did not return a value. The attribute may not be supported.')
            return dict(value=value)
        if operation == 'write':
            value = parameters.get('value')
            if not isinstance(value, (str, int, float, bool)) or value == '' or len(str(value)) > 1000:
                raise ValueError('Enter a value')
            service = 'set_zigbee_cluster_attribute'
            data = dict(attribute=int(parameters['attribute']), value=value)
        else:
            command_type, command = parameters['command'].split(':')
            service = 'issue_zigbee_cluster_command'
            data = dict(command=int(command), command_type=command_type, params=parameters['params'])
        await self.ha.call('call_service', timeout=timeout, domain='zha', service=service,
                           service_data={**target, **data})
        return dict(accepted=True, note='Home Assistant accepted the request. Check the physical result.')

    async def execute_network(self, operation, parameters, timeout, config):
        await self.discover(config)
        if operation not in [item['id'] for item in self.network_operations()]:
            raise ValueError('This network operation is not available')
        if operation == 'scan_zha':
            # ZHA starts this scan but never sends a WebSocket result.
            await self.ha.notify('zha/topology/update')
            return dict(started=True, note='ZHA does not report when the scan finishes.')
        if operation == 'scan_z2m':
            routes = parameters.get('routes', False)
            if type(routes) is not bool:
                raise ValueError('routes must be true or false')
            data = await self.z2m.request('networkmap', dict(type='raw', routes=routes), 600)
            self.z2m.topology = (data or {}).get('value') or {}
            nodes = self.z2m.topology.get('nodes', [])
            return dict(nodes=len(nodes), links=len(self.z2m.topology.get('links', [])),
                        incomplete=[dict(name=n.get('friendlyName'), failed=n['failed'])
                                    for n in nodes if n.get('failed')])
        return await self.z2m.request(
            {'z2m_health': 'health_check', 'z2m_coordinator': 'coordinator_check'}[operation], {}, timeout)
