"""Compact Matter / Thread overview: connectivity versus distance, and data access.

This module reads stored samples and the Matter Server cache. The optional report observation
only listens to events that the Matter Server already forwards. No device request is sent here."""
import asyncio, json, logging, math, sqlite3, time
from datetime import datetime, timezone
from aiohttp import web
from matter_client import MatterReportListener
from matter_commands import cluster_pairs  # Also loads the SDK cluster registry.
from chip.clusters.ClusterObjects import ALL_CLUSTERS, ALL_ATTRIBUTES, ALL_EVENTS

LOG = logging.getLogger('connectivity.overview')
ROLES = {0: 'Unspecified', 1: 'Unassigned', 2: 'Sleepy end device', 3: 'End device',
         4: 'Router-eligible end device', 5: 'Router', 6: 'Leader'}
# Cluster groups for the data-access view. Everything not listed is an application cluster.
METADATA = {29, 40, 43, 44, 45, 46, 57, 64, 65}
NETWORK = {49, 51, 52, 53, 54, 55, 70}
SYSTEM = {3, 4, 30, 31, 41, 42, 48, 50, 56, 60, 62, 63}
# Matter scaling of common measured values, used only for an extra readable label.
SCALES = {(1026, 0): (.01, '°C'), (1026, 1): (.01, '°C'), (1026, 2): (.01, '°C'),
          (1029, 0): (.01, '%'), (1029, 1): (.01, '%'), (1029, 2): (.01, '%'),
          (1027, 0): (.1, 'kPa'), (47, 11): (1, 'mV'), (47, 12): (.5, '%')}
CHUNK = 1000
FRAMEWORK = ("json_extract(payload,'$.timestamp','$.source','$.ok','$.timeout','$.warmup','$.elapsed_ms',"
             "'$.actual_interval_s','$.conditions.distance_m','$.neighbors','$.error')")
LEGACY = "json_extract(payload,'$.timestamp','$.ok','$.elapsed_ms','$.distance_m','$.neighbors','$.error','$.interval_s')"


def utc():
    return datetime.now(timezone.utc).isoformat()


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def seconds(text):
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return None


def quantile(values, p):
    if not values:
        return None
    values = sorted(values)
    position = (len(values) - 1) * p
    low = math.floor(position)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (position - low)


def preview(value, limit=160):
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit - 1] + '…'


def readable(cluster, attribute, value):
    scale = SCALES.get((cluster, attribute))
    value = number(value)
    if not scale or value is None:
        return None
    return f'{round(value * scale[0], 3):g} {scale[1]}'


def cluster_name(cluster):
    known = ALL_CLUSTERS.get(cluster)
    return known.__name__ if known else f'Cluster 0x{cluster:04X}'


def element_name(registry, cluster, element):
    known = registry.get(cluster, {}).get(element)
    return known.__name__ if known else f'0x{element:04X}'


def path_name(path, registry):
    try:
        endpoint, cluster, element = map(int, str(path).split('/'))
    except ValueError:
        return str(path)
    return f'Endpoint {endpoint} · {cluster_name(cluster)}.{element_name(registry, cluster, element)}'


# Connectivity versus distance ------------------------------------------------------------------

class Stats:
    """Mergeable count, mean, population standard deviation, minimum, and maximum."""
    __slots__ = ('n', 'total', 'squares', 'low', 'high')

    def __init__(self):
        self.n = 0; self.total = 0.0; self.squares = 0.0; self.low = None; self.high = None

    def add(self, value):
        self.n += 1; self.total += value; self.squares += value * value
        self.low = value if self.low is None else min(self.low, value)
        self.high = value if self.high is None else max(self.high, value)

    def merge(self, other):
        if not other.n:
            return
        self.n += other.n; self.total += other.total; self.squares += other.squares
        self.low = other.low if self.low is None else min(self.low, other.low)
        self.high = other.high if self.high is None else max(self.high, other.high)

    def result(self):
        if not self.n:
            return None
        mean = self.total / self.n
        return dict(n=self.n, mean=mean, std=math.sqrt(max(0.0, self.squares / self.n - mean * mean)),
                    min=self.low, max=self.high)


class Bucket:
    """Reads and link measurements recorded at one distance."""
    def __init__(self):
        self.reads = 0; self.ok = 0; self.timeouts = 0; self.latency = []; self.links = {}; self.sessions = set()

    def link(self, name):
        return self.links.setdefault(name, (Stats(), Stats()))

    def merge(self, other):
        self.reads += other.reads; self.ok += other.ok; self.timeouts += other.timeouts
        self.latency.extend(other.latency)
        for name, (rssi, quality) in other.links.items():
            mine = self.link(name)
            mine[0].merge(rssi); mine[1].merge(quality)


class Timeline:
    """Bounded time bins per run; doubling the width preserves counts and link statistics."""
    LIMIT = 600

    def __init__(self):
        self.width = 1.0; self.bins = {}

    def bucket(self, moment):
        key = math.floor(moment / self.width)
        self.bins.setdefault(key, Bucket())
        while len(self.bins) > self.LIMIT:
            self.width *= 2
            merged = {}
            for old, bucket in self.bins.items():
                merged.setdefault(old // 2, Bucket()).merge(bucket)
            self.bins = merged
        return self.bins[math.floor(moment / self.width)]

    def result(self, session):
        return dict(session=session, interval_s=self.width, points=[dict(
            timestamp=key * self.width, reads=b.reads, successful=b.ok, timeouts=b.timeouts,
            success_rate=100 * b.ok / b.reads if b.reads else None,
            links={name: dict(rssi=r.result(), lqi=q.result()) for name, (r, q) in b.links.items()})
            for key, b in sorted(self.bins.items()) if b.reads or b.links])


class Session:
    """Incremental summary of one recorded run for one device. Rows are only ever appended."""
    def __init__(self, kind, sid):
        self.kind = kind; self.sid = sid; self.count = 0; self.last_id = 0; self.buckets = {}
        self.reads = 0; self.ok = 0; self.achieved = []; self.diagnostics = []; self.diagnostic_count = 0
        self.previous = None; self.previous_diagnostic = None
        self.first = None; self.name = None; self.requested = None
        self.timeline = Timeline()

    def add(self, row):
        if self.kind == 'legacy':
            timestamp, ok, elapsed, distance, neighbors, error, interval = row
            source, timeout, warmup, actual = 'remote_read', None, False, None
            moment = seconds(timestamp)
            if moment is not None and self.previous is not None:
                actual = moment - self.previous
            self.previous = moment if moment is not None else self.previous
            if self.requested is None:
                self.requested = number(interval)
        else:
            timestamp, source, ok, timeout, warmup, elapsed, actual, distance, neighbors, error = row
            moment = seconds(timestamp)
        self.first = self.first or timestamp
        if warmup:
            return
        distance = number(distance)
        key = round(float(distance), 3) if distance is not None and distance >= 0 else None
        bucket = self.buckets.get(key)
        if bucket is None:
            bucket = self.buckets[key] = Bucket()
        timeline = self.timeline.bucket(moment) if moment is not None and (
            source == 'remote_read' or source == 'matter_report' and ok is True and isinstance(neighbors, list) and neighbors) else None
        if source == 'remote_read':
            bucket.reads += 1; self.reads += 1
            if timeline is not None:
                timeline.reads += 1
            if ok is True:
                bucket.ok += 1; self.ok += 1
                if timeline is not None:
                    timeline.ok += 1
                if number(elapsed) is not None:
                    bucket.latency.append(elapsed)
            elif timeout is True or (timeout is None and 'timeout' in str(error or '').lower()):
                bucket.timeouts += 1
                if timeline is not None:
                    timeline.timeouts += 1
            if number(actual) is not None and actual >= 0:
                self.achieved.append(actual)
        # Cache snapshots repeat stored values, so only fresh reads and reports describe the link.
        if source in ('remote_read', 'matter_report') and ok is True and isinstance(neighbors, list) and neighbors:
            if source == 'remote_read' and moment is not None:
                self.diagnostic_count += 1
                if self.previous_diagnostic is not None:
                    self.diagnostics.append(moment - self.previous_diagnostic)
                self.previous_diagnostic = moment
            for item in neighbors:
                if not isinstance(item, dict) or item.get('neighbor') is None:
                    continue
                rssi, quality = number(item.get('last_rssi')), number(item.get('lqi'))
                rssi = rssi if rssi is not None and -128 < rssi < 127 else None  # 127 means invalid.
                quality = quality if quality is not None and 0 <= quality <= 3 else None
                if rssi is None and quality is None:
                    continue
                for target in (bucket, timeline) if timeline is not None else (bucket,):
                    stats = target.link(str(item['neighbor']))
                    if rssi is not None:
                        stats[0].add(rssi)
                    if quality is not None:
                        stats[1].add(quality)


class DistanceAnalysis:
    def __init__(self, storage):
        self.storage = storage; self.db = storage.db; self.cache = {}; self.lock = asyncio.Lock()

    def present(self, node):
        found = {('framework', sid): (count, last) for sid, count, last in self.db.execute(
            'SELECT session,COUNT(*),MAX(id) FROM framework_samples WHERE node=? GROUP BY session', (node,)).fetchall()}
        try:
            found.update({('legacy', sid): (count, last) for sid, count, last in self.db.execute(
                "SELECT session,COUNT(*),MAX(rowid) FROM samples WHERE CAST(json_extract(payload,'$.node_id') AS TEXT)=? "
                'GROUP BY session', (node,)).fetchall()})
        except sqlite3.OperationalError:
            pass  # The legacy table only exists when server.py created it.
        return found

    def describe(self, session):
        if session.kind == 'framework':
            run = self.storage.run(session.sid) or {}
            config = run.get('configuration') or {}
            session.name = run.get('name'); session.first = run.get('started_at') or session.first
            session.requested = number(config.get('interval'))
        else:
            row = self.db.execute('SELECT payload FROM runs WHERE session=?', (session.sid,)).fetchone()
            run = json.loads(row[0]) if row else {}
            session.name = 'Compatibility tool run'; session.first = run.get('started_at') or session.first
            session.requested = number(run.get('interval_s'))

    async def extend(self, session, node):
        if session.kind == 'framework':
            sql = f'SELECT id,{FRAMEWORK} FROM framework_samples WHERE session=? AND node=? AND id>? ORDER BY id LIMIT {CHUNK}'
        else:
            sql = (f'SELECT rowid,{LEGACY} FROM samples WHERE session=? AND '
                   f"CAST(json_extract(payload,'$.node_id') AS TEXT)=? AND rowid>? ORDER BY rowid LIMIT {CHUNK}")
        while True:
            rows = self.db.execute(sql, (session.sid, node, session.last_id)).fetchall()
            for identifier, values in rows:
                session.add(json.loads(values))
                session.last_id = identifier; session.count += 1
            if len(rows) < CHUNK:
                return
            await asyncio.sleep(0)  # Keep acquisition responsive during a long first scan.

    async def sessions(self, node):
        async with self.lock:
            cache = self.cache.setdefault(node, {})
            present = self.present(node)
            for key in [key for key in cache if key not in present]:
                del cache[key]  # Deleted run.
            for key, (count, last) in present.items():
                session = cache.get(key)
                if session is None or count < session.count:
                    session = cache[key] = Session(*key)
                    await self.extend(session, node)
                    self.describe(session)
                elif last > session.last_id:
                    await self.extend(session, node)
            return list(cache.values())

    async def report(self, node, exclude=()):
        sessions = await self.sessions(node)
        included = [s for s in sessions if s.sid not in exclude]
        buckets = {}
        for session in included:
            for key, bucket in session.buckets.items():
                target = buckets.setdefault(key, Bucket())
                target.merge(bucket); target.sessions.add(session.sid)
        totals = {}
        for bucket in buckets.values():
            for name, (rssi, quality) in bucket.links.items():
                totals[name] = totals.get(name, 0) + max(rssi.n, quality.n)
        order = lambda key: (key is None, key or 0)
        distances = []
        for key in sorted(buckets, key=order):
            b = buckets[key]
            distances.append(dict(
                distance_m=key, sessions=len(b.sessions), reads=b.reads, successful=b.ok, timeouts=b.timeouts,
                success_rate=100 * b.ok / b.reads if b.reads else None,
                timeout_rate=100 * b.timeouts / b.reads if b.reads else None,
                latency=dict(n=len(b.latency), median=quantile(b.latency, .5), p95=quantile(b.latency, .95)),
                links={name: dict(rssi=r.result(), lqi=q.result()) for name, (r, q) in b.links.items()}))
        groups = {}
        for session in included:
            if not session.reads:
                continue
            group = groups.setdefault(session.requested, dict(sessions=0, reads=0, ok=0, achieved=[], latency=[]))
            group['sessions'] += 1; group['reads'] += session.reads; group['ok'] += session.ok
            group['achieved'] += session.achieved
            group['latency'] += [value for bucket in session.buckets.values() for value in bucket.latency]
        intervals = [dict(requested_s=key, sessions=g['sessions'], reads=g['reads'],
                          success_rate=100 * g['ok'] / g['reads'] if g['reads'] else None,
                          achieved_median_s=quantile(g['achieved'], .5), achieved_p95_s=quantile(g['achieved'], .95),
                          latency_median_ms=quantile(g['latency'], .5), latency_p95_ms=quantile(g['latency'], .95))
                     for key, g in sorted(groups.items(), key=lambda item: order(item[0]))]
        diagnostics = [value for session in included for value in session.diagnostics]
        return dict(
            neighbors=[dict(neighbor=name, observations=count) for name, count in sorted(totals.items(), key=lambda i: -i[1])],
            distances=distances,
            timeline=[s.timeline.result(f'{s.kind}:{s.sid}') for s in included],
            rates=dict(intervals=intervals, diagnostic_samples=sum(s.diagnostic_count for s in included),
                       diagnostic_interval_median_s=quantile(diagnostics, .5)),
            sessions=sorted([dict(id=s.sid, kind=s.kind, name=s.name, started_at=s.first, samples=s.count, reads=s.reads,
                                  distances=sorted(k for k in s.buckets if k is not None), included=s.sid not in exclude)
                             for s in sessions], key=lambda s: s['started_at'] or '', reverse=True))


# Data access ---------------------------------------------------------------------------------

def int_list(value):
    return value if isinstance(value, list) and all(type(item) is int for item in value) else None


def access_summary(node):
    """Describe what a node exposes, using only the Matter Server cache."""
    a = node.get('attributes', {})
    clusters = []
    for endpoint, cluster in cluster_pairs(a):
        prefix = f'{endpoint}/{cluster}/'
        listed = int_list(a.get(prefix + '65531'))
        ids = listed if listed is not None else sorted(
            int(p.rsplit('/', 1)[1]) for p in a if p.startswith(prefix) and p.rsplit('/', 1)[1].isdecimal())
        attributes = [dict(id=i, name=element_name(ALL_ATTRIBUTES, cluster, i), cached=prefix + str(i) in a,
                           value=preview(a.get(prefix + str(i))), readable=readable(cluster, i, a.get(prefix + str(i))))
                      for i in ids if i < 0xFFF8]  # Global list attributes are not data.
        events = int_list(a.get(prefix + '65530'))
        source = 'advertised' if events is not None else 'sdk'
        if events is None:
            events = sorted(ALL_EVENTS.get(cluster, {}))
        commands = int_list(a.get(prefix + '65529'))
        clusters.append(dict(
            endpoint=endpoint, cluster_id=cluster, name=cluster_name(cluster),
            group='metadata' if cluster in METADATA else 'network' if cluster in NETWORK else 'system' if cluster in SYSTEM else 'application',
            attributes=attributes, attribute_source='advertised' if listed is not None else 'cache',
            events=[dict(id=e, name=element_name(ALL_EVENTS, cluster, e)) for e in events], event_source=source,
            commands=len(commands) if commands is not None else None))

    def reported(cluster, attribute):
        return next((v for p, v in a.items() if p.split('/')[1:] == [str(cluster), str(attribute)]), None)
    icd_paths = [p for p in a if p.split('/')[1:2] == ['70']]
    features = number(reported(70, 65532))
    icd = dict(detected=bool(icd_paths), idle_s=reported(70, 0), active_ms=reported(70, 1), threshold_ms=reported(70, 2),
               check_in=bool(int(features) & 1) if features is not None else None,
               long_idle=bool(int(features) & 4) if features is not None else None,
               operating_mode={0: 'Short idle time (SIT)', 1: 'Long idle time (LIT)'}.get(reported(70, 7)))
    role = reported(53, 1)
    return dict(node_id=str(node.get('node_id')), available=node.get('available'), clusters=clusters, icd=icd,
                thread=dict(role=role, role_name=ROLES.get(role), channel=reported(53, 0), network_name=reported(53, 2)),
                counts=dict(endpoints=len({c['endpoint'] for c in clusters}), clusters=len(clusters),
                            attributes=sum(len(c['attributes']) for c in clusters),
                            events=sum(len(c['events']) for c in clusters if c['event_source'] == 'advertised'),
                            sdk_events=sum(len(c['events']) for c in clusters if c['event_source'] == 'sdk')))


class ReportObserver:
    """Listen to forwarded reports and events for one node at a time. Sends no device request."""
    def __init__(self, url, db):
        self.url = url; self.db = db; self.task = None; self.window = None; self.started = 0; self.connected_at = None
        db.execute('CREATE TABLE IF NOT EXISTS thread_observations(node TEXT PRIMARY KEY,payload TEXT NOT NULL)'); db.commit()

    @property
    def active(self):
        return self.task is not None and not self.task.done()

    def start(self, node, minutes):
        if self.active:
            raise ValueError(f"A report observation is already running for node #{self.window['node']}")
        self.window = dict(node=node, started_at=utc(), ended_at=None, end_reason=None, duration_s=minutes * 60,
                           listening_s=0, state='starting', reason='', attributes={}, events={})
        self.started = time.monotonic(); self.connected_at = None
        self.task = asyncio.create_task(self.run())

    async def stop(self):
        if self.active:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

    async def run(self):
        reason = 'Duration reached'
        listener = MatterReportListener(self.url, self.attribute, self.state, self.event)
        try:
            await asyncio.wait_for(listener.run(), self.window['duration_s'])
        except (TimeoutError, asyncio.TimeoutError):
            pass
        except asyncio.CancelledError:
            reason = 'Stopped by user'
            raise
        finally:
            self.mark('finished', reason)
            self.window.update(ended_at=utc(), end_reason=reason)
            self.db.execute('INSERT OR REPLACE INTO thread_observations VALUES (?,?)',
                            (self.window['node'], json.dumps(self.window, allow_nan=False))); self.db.commit()

    def mark(self, status, reason):
        """Count listening time only while the event stream is connected."""
        now = time.monotonic()
        if status == 'connected':
            self.connected_at = self.connected_at or now
        elif self.connected_at is not None:
            self.window['listening_s'] += now - self.connected_at; self.connected_at = None
        self.window.update(state=status, reason=reason)

    async def state(self, status, reason):
        self.mark(status, reason)

    def record(self, kind, path, value):
        moment = time.monotonic() - self.started
        entry = self.window[kind].setdefault(path, dict(count=0, first_s=None, last_s=None, intervals=[], value=None))
        if entry['last_s'] is not None and len(entry['intervals']) < 1000:
            entry['intervals'].append(moment - entry['last_s'])
        entry['count'] += 1; entry['last_s'] = moment; entry['value'] = preview(value)
        if entry['first_s'] is None:
            entry['first_s'] = moment

    async def attribute(self, node, path, value):
        if node == self.window['node']:
            self.record('attributes', path, value)

    async def event(self, data):
        if str(data.get('node_id')) == self.window['node']:
            self.record('events', f"{data.get('endpoint_id')}/{data.get('cluster_id')}/{data.get('event_id')}", data.get('data'))

    def summary(self, node):
        window, live = (self.window, self.active) if self.window and self.window['node'] == node else (None, False)
        if window is None:
            row = self.db.execute('SELECT payload FROM thread_observations WHERE node=?', (node,)).fetchone()
            window = json.loads(row[0]) if row else None
        busy = self.window['node'] if self.active else None
        if window is None:
            return dict(active=False, busy_node=busy)
        listening = window['listening_s'] + (time.monotonic() - self.connected_at if live and self.connected_at else 0)

        def items(kind, registry):
            result = []
            for path, entry in window[kind].items():
                result.append(dict(path=path, name=path_name(path, registry), count=entry['count'],
                                   median_interval_s=quantile(entry['intervals'], .5),
                                   min_interval_s=min(entry['intervals']) if entry['intervals'] else None,
                                   per_hour=entry['count'] * 3600 / listening if listening > 0 else None, value=entry['value']))
            return sorted(result, key=lambda item: -item['count'])
        return dict(active=live, busy_node=busy, node=window['node'], started_at=window['started_at'],
                    ended_at=window['ended_at'], end_reason=window['end_reason'], duration_s=window['duration_s'],
                    elapsed_s=time.monotonic() - self.started if live else None, listening_s=listening,
                    state=window['state'], reason=window['reason'],
                    attributes=items('attributes', ALL_ATTRIBUTES), events=items('events', ALL_EVENTS))


def run_state(manager, shared):
    run = manager.run
    if not run:
        return dict(active=False, legacy_running=bool(shared.get('running')))
    config = run['configuration']
    timed = config.get('termination') == 'automatic' and config.get('limit_kind') == 'time'
    return dict(active=manager.active, id=run['id'], name=run.get('name'), state=run.get('state'),
                elapsed_s=manager.elapsed(), duration_s=config['duration_minutes'] * 60 if timed else None,
                device_ids=config.get('device_ids', []), conditions=config.get('conditions') or {},
                distance_m=(config.get('conditions') or {}).get('distance_m'), legacy_running=bool(shared.get('running')))


def install(app, manager, rpc, shared, url):
    analysis = DistanceAnalysis(manager.storage)
    observer = ReportObserver(url, manager.storage.db)

    def node_id(value):
        value = str(value or '')
        if not value.isdecimal():
            raise ValueError('Select a Matter device')
        return value

    async def handler(request):
        try:
            operation = request.match_info['operation']
            if operation == 'analysis':
                node = node_id(request.query.get('id'))
                exclude = {item for item in request.query.get('exclude', '').split(',') if item}
                if len(exclude) > 500:
                    raise ValueError('Too many excluded runs')
                result = await analysis.report(node, exclude)
                return web.json_response(dict(node_id=node, **result, observation=observer.summary(node),
                                              run=run_state(manager, shared)))
            if operation == 'access':
                node = node_id(request.query.get('id'))
                found = next((n for n in await rpc('get_nodes') if str(n.get('node_id')) == node), None)
                if found is None:
                    raise ValueError('Device not found in the Matter Server')
                return web.json_response(access_summary(found))
            if operation == 'observe':
                body = await request.json()
                if body.get('action') == 'stop':
                    await observer.stop()
                else:
                    minutes = number(body.get('minutes'))
                    if minutes is None or not 0.5 <= minutes <= 1440:
                        raise ValueError('Observation duration must be 0.5-1440 minutes')
                    observer.start(node_id(body.get('id')), minutes)
                return web.json_response({'ok': True})
            raise ValueError('Unknown operation')
        except (ValueError, KeyError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400)
        except Exception as error:
            LOG.exception('overview_failure')
            return web.json_response({'error': str(error) or type(error).__name__}, status=502)

    app.router.add_get('/api/thread/{operation:analysis|access}', handler)
    app.router.add_post('/api/thread/{operation:observe}', handler)

    async def cleanup(app):
        await observer.stop()
    app.on_cleanup.append(cleanup)
    return analysis, observer
