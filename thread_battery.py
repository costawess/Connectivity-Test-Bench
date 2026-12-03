"""Battery analysis for Matter / Thread devices. Read-only: no device request is sent.

Battery history comes from Home Assistant: long-term hourly statistics, which the recorder keeps
indefinitely, plus recent state history. The level now comes from Home Assistant or, for a device
Home Assistant does not know, from the Matter Server cache."""
import asyncio, logging, math, sqlite3, time
from datetime import datetime, timezone
from aiohttp import web
from ha_client import HAError, HAUnavailable

LOG = logging.getLogger('connectivity.battery')
PERIODS = {7: 'hour', 30: 'hour', 90: 'hour', 365: 'day'}
JUMP = 10          # A rise of at least this many percentage points means a new or recharged battery.
DAY_MS = 86400000
MAX_POINTS = 400   # Points per device sent for drawing; the trend uses every point.
CACHE_S = 60
INVALID = {'unavailable', 'unknown', '', None}


def to_ms(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value) if value > 1e11 else float(value) * 1000  # Milliseconds or seconds.
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp() * 1000
    return None


def percent(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 0 <= value <= 100 else None


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def fit(points):
    """Least-squares line through (time, level). Slope in percentage points per day."""
    n = len(points)
    if n < 2:
        return None
    t0 = points[0][0]
    xs = [(t - t0) / DAY_MS for t, _ in points]
    ys = [v for _, v in points]
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    intercept = my - slope * mx
    total = sum((y - my) ** 2 for y in ys)
    residual = sum((y - intercept - slope * x) ** 2 for x, y in zip(xs, ys))
    return dict(slope=slope, intercept=intercept, start_ms=t0, span_days=xs[-1],
                r2=1 - residual / total if total > 0 else None, points=n)


def analyze(points, level, now_ms):
    """Trend, drain rate, and remaining time since the last battery change."""
    points = sorted(points)
    replaced_at, start = None, 0
    for i in range(1, len(points)):
        if points[i][1] - points[i - 1][1] >= JUMP:
            start, replaced_at = i, points[i][0]
    used = points[start:]
    if level is None and used:
        level = used[-1][1]
    result = dict(level=level, replaced_at=replaced_at, trend=None, drain_per_day=None, remaining_days=None,
                  empty_at=None, confidence=None, fit_points=len(used), span_days=None, r2=None, status='Not enough history')
    line = fit(used)
    if line is None:
        return result
    value = lambda ms: line['intercept'] + line['slope'] * (ms - line['start_ms']) / DAY_MS
    result.update(span_days=line['span_days'], r2=line['r2'],
                  trend=dict(start_ms=line['start_ms'], start=value(line['start_ms']), end_ms=now_ms, end=value(now_ms)))
    if line['span_days'] < 1:
        result['status'] = 'Needs at least one day of history'
        return result
    drain = -line['slope']
    result['drain_per_day'] = drain
    observed = drain * line['span_days']
    # Battery levels are reported in steps, so a trend smaller than one step is uncertain.
    result['confidence'] = 'low' if observed < 1 or len(used) < 10 else 'normal'
    if drain <= 0 or level is None:
        result['status'] = 'No measurable drain'
        return result
    result['remaining_days'] = level / drain
    result['empty_at'] = now_ms + result['remaining_days'] * DAY_MS
    result['status'] = 'Estimated'
    return result


def downsample(points, limit=MAX_POINTS):
    """Average into equal time buckets, keeping the first and last point."""
    if len(points) <= limit:
        return points
    first, last = points[0][0], points[-1][0]
    width = (last - first) / (limit - 2) or 1
    buckets = {}
    for t, v in points[1:-1]:
        bucket = buckets.setdefault(int((t - first) / width), [0, 0.0, 0.0])
        bucket[0] += 1; bucket[1] += t; bucket[2] += v
    return [points[0]] + [[total_t / n, total_v / n] for n, total_t, total_v in (buckets[k] for k in sorted(buckets))] + [points[-1]]


def read_counts(path, since):
    """Successful device responses recorded by this app since a UTC time, per Matter node."""
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True) if path else None
    return counts(db, since, close=True) if db else {}


def counts(db, since, close=False):
    result = {}
    try:
        queries = [
            "SELECT node,COUNT(*) FROM framework_samples WHERE json_extract(payload,'$.timestamp')>=? "
            "AND json_extract(payload,'$.source')='remote_read' AND json_extract(payload,'$.ok')=1 GROUP BY node",
            "SELECT CAST(json_extract(payload,'$.node_id') AS TEXT),COUNT(*) FROM samples "
            "WHERE json_extract(payload,'$.timestamp')>=? AND json_extract(payload,'$.ok')=1 GROUP BY 1"]
        for sql in queries:
            try:
                for node, count in db.execute(sql, (since,)).fetchall():
                    result[str(node)] = result.get(str(node), 0) + count
            except sqlite3.OperationalError:
                pass  # The table does not exist in this database.
    finally:
        if close:
            db.close()
    return result


class BatteryAnalysis:
    def __init__(self, ha, discover, db):
        self.ha = ha; self.discover = discover; self.db = db
        self.cache = {}; self.lock = asyncio.Lock()

    def database_path(self):
        row = next((r for r in self.db.execute('PRAGMA database_list').fetchall() if r[1] == 'main'), None)
        return row[2] if row and row[2] else None

    async def app_reads(self, since):
        path = self.database_path()
        if path:  # A separate read-only connection, so a long count never blocks acquisition.
            return await asyncio.to_thread(read_counts, path, since)
        return counts(self.db, since)

    async def report(self, days):
        if days not in PERIODS:
            raise ValueError('Choose 7, 30, 90, or 365 days')
        async with self.lock:
            cached = self.cache.get(days)
            if cached and time.monotonic() - cached[0] < CACHE_S:
                return cached[1]
            result = await self.build(days)
            self.cache[days] = (time.monotonic(), result)
            return result

    async def build(self, days):
        now_ms = time.time() * 1000
        start_ms = now_ms - days * DAY_MS
        devices = await self.discover()
        reads = await self.app_reads(iso(start_ms))
        ha_error, states, entities = None, {}, []
        try:
            (_, entities, _), state_list = await asyncio.gather(self.ha.registries(), self.ha.call('get_states', timeout=30))
            states = {s['entity_id']: s for s in state_list if isinstance(s, dict) and 'entity_id' in s}
        except (HAUnavailable, HAError) as error:
            ha_error = str(error)

        def attributes(entity_id):
            return (states.get(entity_id) or {}).get('attributes') or {}
        rows = []
        for device in devices:
            own = [e['entity_id'] for e in entities if device.get('ha_device_id') and e.get('device_id') == device['ha_device_id']
                   and not e.get('disabled_by') and e.get('entity_id') in states]
            battery = next((e for e in own if attributes(e).get('device_class') == 'battery'
                            and attributes(e).get('unit_of_measurement') == '%'), None)
            voltage = next((e for e in own if attributes(e).get('device_class') == 'voltage'
                            and 'battery' in (e + ' ' + str(attributes(e).get('friendly_name', ''))).lower()), None)
            if not battery and device.get('power_source') != 'Battery' and device.get('battery_percent') is None:
                continue  # Mains-powered device.
            rows.append(dict(device=device, entities=own, battery=battery, voltage=voltage))

        statistics, history = {}, {}
        if not ha_error:
            ids = [r['battery'] for r in rows if r['battery']]
            entity_ids = sorted({e for r in rows for e in r['entities']})
            try:
                if ids:
                    statistics = await self.ha.call('recorder/statistics_during_period', timeout=60, start_time=iso(start_ms),
                                                    end_time=iso(now_ms), statistic_ids=ids, period=PERIODS[days], types=['mean'])
                if entity_ids:
                    history = await self.ha.call('history/history_during_period', timeout=60, start_time=iso(start_ms),
                                                 end_time=iso(now_ms), entity_ids=entity_ids, minimal_response=True,
                                                 no_attributes=True, significant_changes_only=False)
            except (HAUnavailable, HAError) as error:
                ha_error = 'Home Assistant history is unavailable: ' + str(error)

        result = []
        for row in rows:
            device, battery, notes = row['device'], row['battery'], []
            current = percent((states.get(battery) or {}).get('state')) if battery else None
            source = 'Home Assistant'
            if current is None and device.get('battery_percent') is not None:
                current = percent(device['battery_percent']); source = 'Matter Server cache'
            points = [[to_ms(item.get('start')), percent(item.get('mean'))] for item in (statistics or {}).get(battery, [])]
            points = [p for p in points if p[0] is not None and p[1] is not None]
            raw = [[to_ms(item.get('lu', item.get('last_updated', item.get('lc', item.get('last_changed'))))),
                    percent(item.get('s', item.get('state')))] for item in (history or {}).get(battery, [])]
            raw = [p for p in raw if p[0] is not None and p[1] is not None and p[0] >= start_ms]
            # Hourly statistics, then the recent states that statistics do not cover yet.
            latest = points[-1][0] + 3600000 if points else -math.inf
            points += [p for p in raw if p[0] > latest]
            recorded = len(points)
            if current is not None and (not points or now_ms - points[-1][0] > 60000):
                points.append([now_ms, current])
            points.sort()
            changes, since = 0, None
            for entity in row['entities']:
                valid = [item for item in (history or {}).get(entity, []) if item.get('s', item.get('state')) not in INVALID]
                changes += max(0, len(valid) - 1)  # The first entry is the state at the start of the window.
                first = to_ms(valid[0].get('lu', valid[0].get('last_updated'))) if valid else None
                since = first if first is not None and (since is None or first < since) else since
            analysis = analyze(points, current, now_ms)
            if not battery:
                notes.append('No battery sensor for this device in Home Assistant, so there is no history.' if not ha_error
                             else 'Home Assistant is unavailable, so there is no history.')
            elif not recorded:
                notes.append('Home Assistant has no recorded battery values in this period.')
            if analysis['confidence'] == 'low':
                notes.append('Low confidence: the battery dropped less than one percentage point, or there are few values.')
            volts = None
            if row['voltage']:
                state = states.get(row['voltage']) or {}
                volts = dict(value=state.get('state'), unit=attributes(row['voltage']).get('unit_of_measurement'))
            result.append(dict(
                id=device['id'], name=device.get('name'), area=device.get('area'), manufacturer=device.get('manufacturer'),
                model=device.get('product_name'), thread=device.get('thread'), entity_id=battery, voltage=volts,
                source=source, points=downsample(points), **analysis,
                samples=dict(app_reads=reads.get(str(device['id']), 0), ha_changes=changes if row['entities'] else None,
                             ha_since_ms=since), notes=notes))
        return dict(days=days, now_ms=now_ms, start_ms=start_ms, ha_error=ha_error, devices=result)


def install(app, ha, discover, db):
    analysis = BatteryAnalysis(ha, discover, db)

    async def handler(request):
        try:
            days = int(request.query.get('days', '30'))
            if request.query.get('refresh') == '1':
                analysis.cache.pop(days, None)
            return web.json_response(await analysis.report(days))
        except (ValueError, KeyError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400)
        except Exception as error:
            LOG.exception('battery_failure')
            return web.json_response({'error': str(error) or type(error).__name__}, status=502)
    app.router.add_get('/api/thread/battery', handler)
    return analysis
