"""Reported Thread topology and bounded passive Matter activity. No radio probes."""
import asyncio
from collections import defaultdict, deque
from datetime import datetime, timezone
import time
from aiohttp import web
from matter_client import MatterReportListener
from thread_overview import ROLES, number, seconds, path_name, ALL_ATTRIBUTES, ALL_EVENTS


def utc():
    return datetime.now(timezone.utc).isoformat()


def address(value):
    """Keep 64-bit addresses out of JavaScript numbers, including unknown neighbors."""
    try:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, int):
            result = value
        elif isinstance(value, str):
            value = value.strip()
            result = int(value, 16 if value.lower().startswith('0x') or any(c in value.lower() for c in 'abcdef') else 10)
        else:
            return None
        return f'0x{result:016X}' if 0 < result < 2**64 - 1 else None
    except (TypeError, ValueError):
        return None


def field(row, tag, name):
    return row.get(str(tag), row.get(name))


def rssi(value):
    value = number(value)
    return value if value is not None and -128 < value < 127 else None


def quality(value):
    value = number(value)
    return value if value is not None and 0 <= value <= 3 else None


def nonnegative(value):
    value = number(value)
    return value if value is not None and value >= 0 else None


def topology(raw_nodes):
    nodes, lookup, tables = {}, defaultdict(list), {}
    for raw in raw_nodes:
        node_id = str(raw.get('node_id', ''))
        if not node_id.isdecimal():
            continue
        attrs = raw.get('attributes') or {}
        thread = {int(p.split('/')[2]): v for p, v in attrs.items()
                  if len(p.split('/')) == 3 and p.split('/')[1] == '53' and p.split('/')[2].isdecimal()}
        # A multi-endpoint node still represents one radio; use a single endpoint consistently.
        endpoints = sorted({p.split('/')[0] for p in attrs if len(p.split('/')) == 3 and p.split('/')[1] == '53'}, key=lambda p: int(p) if p.isdecimal() else 0)
        if endpoints:
            thread = {int(p.split('/')[2]): v for p, v in attrs.items()
                      if p.startswith(endpoints[0] + '/53/') and p.split('/')[2].isdecimal()}
        key = 'matter:' + node_id
        role = thread.get(1)
        battery = next((v for p, v in attrs.items() if p.split('/')[1:] == ['47', '12']), None)
        node = dict(id=key, node_id=node_id, kind='matter', name=str(attrs.get('0/40/5') or attrs.get('0/40/3') or 'Node ' + node_id)[:160],
                    manufacturer=attrs.get('0/40/1'), model=attrs.get('0/40/3'), available=raw.get('available'),
                    transport='Thread' if endpoints else 'Wi-Fi' if any('/54/' in p for p in attrs) else 'Unknown',
                    address=address(thread.get(63)), network_id=address(thread.get(4)), network_name=thread.get(2),
                    role=role, role_name=ROLES.get(role, 'Unknown'), channel=number(thread.get(0)),
                    pan_id=number(thread.get(3)), rloc16=number(thread.get(64)), partition_id=number(thread.get(9)),
                    battery_percent=battery / 2 if type(battery) is int and 0 <= battery <= 200 else None,
                    counters={name: nonnegative(thread.get(attr)) for name, attr in [('tx_total', 22), ('rx_total', 39), ('tx_retries', 33), ('parent_changes', 21)]},
                    faults=thread.get(62) if isinstance(thread.get(62), list) else [],
                    neighbor_table_available=isinstance(thread.get(7), list), alerts=[])
        nodes[key] = node
        if node['address']:
            lookup[node['address']].append(node)
        tables[key] = thread.get(7)
        if node['available'] is False:
            node['alerts'].append(dict(level='error', text='Unavailable according to the Matter Server'))
        if endpoints and role in (0, 1):
            node['alerts'].append(dict(level='warning', text='Thread role is unspecified or unassigned'))
        if node['faults']:
            node['alerts'].append(dict(level='error', text='Active Thread network faults: ' + ', '.join(str(f) for f in node['faults'])))
    edges = {}
    for source, table in tables.items():
        if not isinstance(table, list):
            continue
        owner = nodes[source]
        for item in table:
            if not isinstance(item, dict):
                continue
            peer = address(field(item, 0, 'extAddress'))
            if peer is None or peer == owner['address']:
                continue
            matches = [n for n in lookup[peer] if not owner['network_id'] or not n['network_id'] or owner['network_id'] == n['network_id']]
            if len(matches) == 1:
                target = matches[0]['id']
            else:
                scope = owner['network_id'] or 'unknown'
                target = 'neighbor:' + scope + ':' + peer
                nodes.setdefault(target, dict(id=target, node_id=None, kind='neighbor', name=peer, address=peer,
                    transport='Thread', network_id=owner['network_id'], network_name=owner['network_name'],
                    available=None, role=None, role_name='Unidentified Thread neighbor', channel=owner['channel'], alerts=[]))
            if target == source:
                continue
            pair = tuple(sorted((source, target)))
            edge = edges.setdefault(pair, dict(id='|'.join(pair), source=pair[0], target=pair[1], observations=[], alerts=[]))
            observation = dict(observer=source, peer=target, rssi=rssi(field(item, 7, 'lastRssi')),
                average_rssi=rssi(field(item, 6, 'averageRssi')), lqi=quality(field(item, 5, 'lqi')),
                age_s=nonnegative(field(item, 1, 'age')), is_child=field(item, 13, 'isChild') if type(field(item, 13, 'isChild')) is bool else None,
                rloc16=number(field(item, 2, 'rloc16')),
                frame_error_rate_raw=nonnegative(field(item, 8, 'frameErrorRate')))
            if not any(o['observer'] == source for o in edge['observations']):
                edge['observations'].append(observation)
            weak = observation['lqi'] is not None and observation['lqi'] <= 1 or observation['rssi'] is not None and observation['rssi'] <= -80
            if weak:
                warning = dict(level='warning', text='Weak reported link (LQI <= 1 or RSSI <= -80 dBm)')
                if warning not in edge['alerts']:
                    edge['alerts'].append(warning)
                if warning not in owner['alerts']:
                    owner['alerts'].append(warning)
    return list(nodes.values()), list(edges.values())


class ThreadMap:
    """One event listener while the map is viewed; its lease expires after 30 seconds."""
    def __init__(self, rpc, manager, shared, url):
        self.rpc = rpc; self.manager = manager; self.shared = shared; self.url = url
        self.task = None; self.deadline = 0; self.allowed = set(); self.activity = {}; self.recent = deque(maxlen=80)
        self.truncated = {}; self.neighbor_updates = {}; self.stream_state = 'idle'; self.started_at = None
        self.lock = asyncio.Lock(); self.raw = []; self.fetched = 0

    def listening(self):
        self.deadline = time.monotonic() + 30
        if self.task is None or self.task.done():
            self.started_at = utc(); self.stream_state = 'connecting'
            self.task = asyncio.create_task(self.listen())

    async def listen(self):
        listener = asyncio.create_task(MatterReportListener(self.url, self.attribute, self.state, self.event).run())
        try:
            while time.monotonic() < self.deadline:
                await asyncio.sleep(min(5, max(.1, self.deadline - time.monotonic())))
        finally:
            listener.cancel(); await asyncio.gather(listener, return_exceptions=True)
            self.stream_state = 'idle'

    async def state(self, state, reason):
        self.stream_state = state  # Reasons may contain connection details; keep them server-side.

    def record(self, node_id, path, kind):
        node_id = str(node_id)
        if node_id not in self.allowed:
            return
        pieces = path.split('/')
        if len(pieces) != 3 or not all(p.isdecimal() for p in pieces):
            return
        now = time.monotonic(); stamp = utc()
        entries = self.activity.setdefault(node_id, deque(maxlen=4096))
        while entries and entries[0][0] < now - 60:
            entries.popleft()
        if len(entries) == entries.maxlen:
            self.truncated[node_id] = now + 60
        entries.append((now, stamp, kind, path))
        self.recent.append(dict(node_id=node_id, timestamp=stamp, kind=kind, path=path,
            name=path_name(path, ALL_ATTRIBUTES if kind == 'report' else ALL_EVENTS)))
        if kind == 'report' and pieces[1:] == ['53', '7']:
            self.neighbor_updates[node_id] = stamp

    async def attribute(self, node_id, path, value):
        self.record(node_id, path, 'report')  # Do not expose attribute payloads or network credentials.

    async def event(self, data):
        self.record(data.get('node_id'), '/'.join(str(data.get(k, '')) for k in ('endpoint_id', 'cluster_id', 'event_id')), 'event')

    def reads(self):
        now = time.time(); result = {}
        # Existing in-memory samples include active experiments with recording disabled.
        rows = list(getattr(self.manager, 'buffer', ())) + list(self.shared.get('samples', ()))[-2000:]
        for row in rows:
            if row.get('warmup') or row.get('source', 'remote_read') != 'remote_read':
                continue
            moment = seconds(row.get('timestamp'))
            if moment is None or not 0 <= now - moment <= 60:
                continue
            node_id = str(row.get('node_id'))
            entry = result.setdefault(node_id, dict(reads_60s=0, failures_60s=0, timeouts_60s=0, last_read_at=None))
            entry['reads_60s'] += 1
            if row.get('ok') is not True:
                entry['failures_60s'] += 1
                if row.get('timeout') is True or 'timeout' in str(row.get('error', '')).lower():
                    entry['timeouts_60s'] += 1
            if not entry['last_read_at'] or seconds(entry['last_read_at']) < moment:
                entry['last_read_at'] = row['timestamp']
        return result

    async def report(self):
        async with self.lock:
            if not self.fetched or time.monotonic() - self.fetched >= 2:
                self.raw = await self.rpc('get_nodes')
                self.fetched = time.monotonic()
            nodes, edges = topology(self.raw)
            self.allowed = {n['node_id'] for n in nodes if n['kind'] == 'matter'}
            for node_id in set(self.activity) - self.allowed:
                self.activity.pop(node_id, None); self.truncated.pop(node_id, None); self.neighbor_updates.pop(node_id, None)
            self.listening()
            now = time.monotonic(); reads = self.reads()
            for node in nodes:
                node_id = node['node_id']; entries = self.activity.get(node_id, ())
                recent = [item for item in entries if now - item[0] <= 60]
                latest = recent[-1] if recent else None
                node['activity'] = dict(reports_60s=sum(e[2] == 'report' for e in recent),
                    events_60s=sum(e[2] == 'event' for e in recent), lower_bound=self.truncated.get(node_id, 0) > now,
                    last_report_at=latest[1] if latest else None, last_name=path_name(latest[3], ALL_ATTRIBUTES if latest[2] == 'report' else ALL_EVENTS) if latest else None,
                    **reads.get(node_id, dict(reads_60s=0, failures_60s=0, timeouts_60s=0, last_read_at=None)))
                node['neighbor_updated_at'] = self.neighbor_updates.get(node_id)
                if node['activity']['failures_60s']:
                    node['alerts'].append(dict(level='warning', text=str(node['activity']['failures_60s']) + ' failed app reads in the last 60 s'))
            alerts = [dict(node=n['id'], **a) for n in nodes for a in n['alerts']]
            if self.stream_state != 'connected':
                alerts.insert(0, dict(node=None, level='warning', text='Matter report stream: ' + self.stream_state.replace('_', ' ')))
            return dict(timestamp=utc(), source='Matter Server cache and forwarded reports', stream=dict(state=self.stream_state, started_at=self.started_at),
                        nodes=nodes, edges=edges, alerts=alerts, recent=[r for r in reversed(self.recent) if r['node_id'] in self.allowed][:30])

    async def close(self, app=None):
        if self.task:
            self.task.cancel(); await asyncio.gather(self.task, return_exceptions=True)
            self.task = None


def install(app, rpc, manager, shared, url):
    monitor = ThreadMap(rpc, manager, shared, url)
    async def handler(request):
        try:
            return web.json_response(await monitor.report())
        except Exception:
            return web.json_response({'error': 'Matter network map is temporarily unavailable. Check the Matter Server connection.'}, status=502)
    app.router.add_get('/api/thread/map', handler)
    app.on_cleanup.append(monitor.close)
    return monitor
