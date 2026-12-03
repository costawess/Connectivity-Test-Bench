"""Experiment engine shared by the Bluetooth, Zigbee, and Wi-Fi workspaces.

Each protocol supplies a driver. The engine owns profiles, scheduling, statistics,
storage, and exports, so every protocol behaves the same way. The Matter/Thread
framework keeps its own engine, configuration, and database.
"""
import asyncio
import copy
import io
import json
import logging
import math
import time
import uuid
import zipfile
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from experiment_config import VERSION, ConfigManager
from experiment_storage import Analyzer, Moments, Storage, csv_text, dumps, utc
from ha_client import HATimeout, HAUnavailable

LOG = logging.getLogger('connectivity.protocols')
SCHEMA_VERSION = 1
ACTIVE = 'remote_read'          # An active request to the device; counted by the analyzer.
INFRASTRUCTURE = 'infrastructure'  # The request never reached a device; not a device failure.


class InfrastructureError(RuntimeError):
    """A local service or adapter failed, so nothing was learned about the device."""


def number(value):
    """Return a finite number, or None. Booleans and text placeholders are not measurements."""
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def age_seconds(timestamp):
    """Age of a timezone-aware ISO timestamp. Naive timestamps have no reliable age."""
    try:
        parsed = datetime.fromisoformat(str(timestamp))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return max(0.0, (datetime.now(timezone.utc)-parsed).total_seconds())


def counter_delta(previous, current):
    """Counter increase, or None when unknown or after a reset."""
    if type(previous) is not int or type(current) is not int or current < previous:
        return None
    return current-previous


# --- Metric and setting definitions -------------------------------------------------

def metric(key, label, unit, group, explanation, kind='measured', *, link=None, plot=False,
           stat=None, unavailable=None):
    """Describe a metric.

    link: field of each reported link that holds the value.
    plot: draw the per-sample value as a time series.
    stat: (operation, per-sample value, ...) aggregated over non-warm-up samples.
    unavailable: (status, reason) for measurements this app cannot obtain.
    """
    return {key: dict(id=key, label=label, unit=unit, group=group, explanation=explanation,
                      kind='derived' if stat else kind, link=link, plot=plot, stat=stat,
                      unavailable=unavailable)}


def request_metrics(probe):
    """Reliability and timing metrics computed by the shared analyzer."""
    result = {}
    reliability = (f'Derived from {probe} and the configured failure threshold. Availability is the '
                   'fraction of probes classified available, and outage durations are bounded by probe '
                   'times. Home Assistant or Supervisor failures are recorded separately and never '
                   'counted as device failures. This is not a radio packet delivery ratio.')
    for key, label, unit in [
            ('requests', 'Total probes', 'probes'), ('successful', 'Successful probes', 'probes'),
            ('failed', 'Failed probes', 'probes'), ('success_rate', 'Probe success rate', '%'),
            ('failure_rate', 'Probe failure rate', '%'), ('timeout_rate', 'Probe timeout rate', '%'),
            ('consecutive_failures', 'Consecutive failures', 'probes'),
            ('max_consecutive_failures', 'Maximum consecutive failures', 'probes'),
            ('availability', 'Observed application availability', '%'),
            ('disconnections', 'Observed outages', 'outages'),
            ('maximum_outage', 'Maximum observed outage', 's'),
            ('total_outage', 'Total observed outage', 's'),
            ('recovery_time', 'Last observed recovery time', 's')]:
        result.update(metric(key, label, unit, 'reliability', reliability, 'derived'))
    timing = (f'Duration of successful {probe}, measured with a monotonic clock. It includes software '
              'and network stages between this app and the device, so it is not radio-only RTT. '
              'Passive samples are excluded.')
    for key, label in [
            ('read_duration', 'Latest successful probe duration'), ('mean_latency', 'Mean probe duration'),
            ('median_latency', 'Median probe duration / P50'), ('min_latency', 'Minimum probe duration'),
            ('max_latency', 'Maximum probe duration'), ('p90', 'P90 probe duration'),
            ('p95', 'P95 probe duration'), ('p99', 'P99 probe duration'),
            ('latency_std', 'Probe duration standard deviation'),
            ('jitter', 'Mean absolute successive duration difference')]:
        result.update(metric(key, label, 'ms', 'timing', timing, 'derived'))
    for key, label, unit in [('actual_interval', 'Actual achieved sampling interval', 's'),
                             ('scheduling_delay', 'Scheduling delay', 'ms')]:
        result.update(metric(key, label, unit, 'timing',
                             'Measured by the scheduler. Slow probes, the concurrency limit, and '
                             'controller load lengthen the requested interval.', 'derived'))
    return result


def setting(section, label, explanation, kind, default, **limits):
    return dict(section=section, label=label, explanation=explanation, kind=kind,
                default=default, **limits)


def numeric(section, label, explanation, default, low, high, integer=False):
    return setting(section, label, explanation, 'number', default,
                   minimum=low, maximum=high, integer=integer)


COMMON_SETTINGS = {
    'name': setting('general', 'Experiment name', 'Human-readable name saved with the run.', 'text',
                    'Connectivity experiment', maximum=200),
    'description': setting('general', 'Description', 'Describe the objective and protocol.',
                           'textarea', '', maximum=10000),
    'interval': numeric('general', 'Sampling interval (s)',
                        'Requested start-to-start interval per device. Actual intervals can be longer '
                        'because of probe duration and the concurrency limit.', 1.0, .1, 3600),
    'radio_interval': numeric('general', 'Diagnostics interval (s)',
                              'Separate cadence for link and network diagnostics. Probes can run more often.',
                              5.0, .5, 3600),
    'timeout': numeric('general', 'Probe timeout (s)',
                       'Maximum local wait per probe. A timeout does not prove that a radio packet was '
                       'lost, and a request already delivered may still finish remotely.', 10.0, .5, 120),
    'allow_concurrent': setting('general', 'Allow controlled concurrent sampling',
                                'Off by default: one sample at a time across devices. Samples of the '
                                'same device always stay sequential.', 'boolean', False),
    'concurrency': numeric('general', 'Maximum concurrent samples',
                           'Global limit used when concurrent sampling is enabled.', 4, 1, 16, True),
    'termination': setting('general', 'Termination',
                           'Automatic stops at the selected limit. Manual continues until Stop or the '
                           'safety sample limit.', 'choice', 'automatic',
                           options=[('automatic', 'Automatic'), ('manual', 'Manual')]),
    'limit_kind': setting('general', 'Stop condition',
                          'Stop after the selected duration or after a total number of samples across '
                          'the selected devices.', 'choice', 'time',
                          options=[('time', 'Run duration'), ('samples', 'Number of samples')]),
    'duration_minutes': numeric('general', 'Experiment duration (minutes)',
                                'Measured with a monotonic clock. Includes warm-up and excludes pauses.',
                                5.0, .01, 1440),
    'count': numeric('general', 'Number of samples',
                     'Total across devices, including warm-up and failed samples.', 60, 1, 10000000, True),
    'warmup_seconds': numeric('general', 'Warm-up period (s)',
                              'Warm-up samples are recorded and marked, but excluded from statistics.',
                              0.0, 0, 3600),
    'max_samples': numeric('general', 'Safety sample limit',
                           'Maximum samples across devices, including with manual termination.',
                           100000, 1, 10000000, True),
    'rolling_window': numeric('general', 'Rolling statistics window (samples/device)',
                              'Recent non-warm-up samples per device used for rolling statistics.',
                              60, 2, 5000, True),
    'auto_resume': setting('general', 'Auto Resume after restart',
                           'Opt-in: after an interrupted run, start a new linked run with the selected '
                           'profile. Probes may be sent automatically when enabled.', 'boolean', False),
    'failure_threshold': numeric('reliability', 'Unavailable after consecutive failures',
                                 'Failed probes required to classify an observed outage. The outage '
                                 'begins at the first failure in that sequence.', 3, 1, 1000, True),
    'record': setting('recording', 'Automatically record raw measurements',
                      'On by default. Off keeps only the bounded live buffer; raw exports and exact '
                      'cumulative percentiles are then unavailable.', 'boolean', True),
    'retention_days': numeric('recording', 'Retention (days; 0 = keep indefinitely)',
                              'Delete completed runs of this protocol after this many days. Zero keeps '
                              'every run. Other protocols are not affected.', 0, 0, 36500, True),
    'chart_window': numeric('visual', 'Chart time window (s)',
                            'Initially visible interval. Zoom with the wheel or controls and drag to pan.',
                            300, 1, 86400),
    **{'show_'+key: setting('visual', label,
                            'Show or hide this component. Acquisition and recording are unchanged.',
                            'boolean', True)
       for key, label in [('cards', 'Metric tables'), ('charts', 'Live time-series charts'),
                          ('rolling', 'Rolling statistics'), ('histogram', 'Duration histogram'),
                          ('cdf', 'Duration CDF'), ('rssi_distribution', 'RSSI distribution'),
                          ('timeline', 'Probe outcome timeline'), ('links', 'Reported links')]},
}

COMMON_CONDITIONS = [
    ('distance_m', 'Distance to the reference radio (m)', 'number'),
    ('environment', 'Environment type', 'text'), ('line_of_sight', 'LOS / NLOS', 'text'),
    ('obstacles', 'Number of obstacles', 'number'), ('obstacle_material', 'Obstacle material', 'text'),
    ('device_orientation', 'Device orientation', 'text'),
    ('antenna_orientation', 'Antenna orientation', 'text'),
    ('device_height_m', 'Device height (m)', 'number'),
    ('reference_height_m', 'Reference radio height (m)', 'number'),
    ('transmit_power_dbm', 'Transmission power (dBm, if known)', 'number'),
    ('interference', 'Known interference sources', 'text'),
    ('power_source', 'Device power source', 'text'), ('battery_percent', 'Battery level (%)', 'number'),
    ('temperature_c', 'Temperature (C)', 'number'), ('humidity_percent', 'Humidity (%)', 'number'),
    ('location', 'Experiment location', 'text'), ('operator', 'Operator name', 'text'),
]


class Definition:
    """Everything that describes a protocol to the engine and to the interface."""

    def __init__(self, protocol, title, groups, metrics, default_metrics, presets,
                 settings=None, conditions=(), introduction=''):
        self.protocol, self.title, self.introduction = protocol, title, introduction
        self.groups, self.metrics, self.presets = groups, metrics, presets
        self.settings = {**COMMON_SETTINGS, **(settings or {})}
        self.conditions = [*COMMON_CONDITIONS, *conditions, ('notes', 'Custom notes', 'textarea')]
        self.default = dict(schema_version=SCHEMA_VERSION, device_ids=[], metrics=list(default_metrics),
                            conditions={'distance_m': 1, 'environment': 'Line of sight'},
                            **{key: spec['default'] for key, spec in self.settings.items()})

    def describe(self):
        return dict(protocol=self.protocol, title=self.title, introduction=self.introduction,
                    groups=self.groups, metrics=self.metrics, settings=self.settings,
                    conditions=self.conditions, default=self.default, version=VERSION)

    @staticmethod
    def check(key, spec, value):
        kind = spec['kind']
        if kind == 'number':
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
                    or not spec['minimum'] <= value <= spec['maximum']:
                raise ValueError(f"{key} must be {spec['minimum']}-{spec['maximum']}")
            if spec['integer']:
                if int(value) != value:
                    raise ValueError(key+' must be an integer')
                return int(value)
            return value
        if kind == 'boolean':
            if type(value) is not bool:
                raise ValueError(key+' must be boolean')
            return value
        if not isinstance(value, str) or len(value) > spec.get('maximum', 1000):
            raise ValueError('Invalid '+key)
        if kind == 'choice':
            if value not in [option for option, _ in spec['options']]:
                raise ValueError('Invalid '+key)
            return value
        value = value.strip()
        return spec['validator'](value) if spec.get('validator') else value

    def validate(self, value):
        if not isinstance(value, dict):
            raise ValueError('Configuration must be an object')
        if value.get('schema_version', SCHEMA_VERSION) != SCHEMA_VERSION:
            raise ValueError('Unsupported configuration schema version')
        unknown = set(value)-set(self.default)
        if unknown:
            raise ValueError('Unknown settings: '+', '.join(sorted(unknown)))
        config = {**copy.deepcopy(self.default), **copy.deepcopy(value)}
        for key, spec in self.settings.items():
            config[key] = self.check(key, spec, config[key])
        ids = config['device_ids']
        if not isinstance(ids, list) or len(ids) > 64 or any(
                not isinstance(i, str) or not 0 < len(i) <= 300 or not i.isprintable() for i in ids):
            raise ValueError('Select up to 64 devices')
        metrics = config['metrics']
        if not isinstance(metrics, list) or any(
                not isinstance(key, str) or key not in self.metrics for key in metrics):
            raise ValueError('Unknown metric')
        config['device_ids'] = list(dict.fromkeys(ids))
        config['metrics'] = list(dict.fromkeys(metrics))
        if not isinstance(config['conditions'], dict) or \
                len(json.dumps(config['conditions'], allow_nan=False)) > 50000:
            raise ValueError('Invalid experimental conditions')
        return config


def public_definition(definition):
    """Definitions contain validators, which are not JSON."""
    described = definition.describe()
    described['settings'] = {key: {name: value for name, value in spec.items() if name != 'validator'}
                             for key, spec in described['settings'].items()}
    return described


class ProfileStore(ConfigManager):
    """Server-side profiles for one protocol. Atomic saving is inherited."""

    def __init__(self, path, definition):
        self.definition = definition
        self.path, self.error, self.document = Path(path), None, self.defaults()
        if not self.path.exists():
            return
        try:
            document = json.loads(self.path.read_text(encoding='utf-8'))
            if document.get('schema_version') != SCHEMA_VERSION:
                raise ValueError('Unsupported profile schema')
            profiles = document.get('profiles')
            if not isinstance(profiles, dict) or not 1 <= len(profiles) <= 100:
                raise ValueError('Invalid profiles')
            document['profiles'] = {self.profile_name(name): definition.validate(config)
                                    for name, config in profiles.items()}
            if document['selected'] not in document['profiles']:
                raise ValueError('Selected profile missing')
            self.document = document
        except Exception as error:
            self.error = 'Defaults recovered; original configuration preserved: '+str(error)

    def defaults(self):
        profiles = {name: self.definition.validate({'name': name, **overrides})
                    for name, overrides in self.definition.presets.items()}
        return dict(schema_version=SCHEMA_VERSION, selected=next(iter(profiles)), profiles=profiles)

    def update(self, body):
        document = copy.deepcopy(self.document)
        profiles = document['profiles']
        action = body.get('action', 'save')
        name = self.profile_name(body.get('name', document['selected']))
        if action in ('save', 'import', 'duplicate'):
            if name not in profiles and len(profiles) >= 100:
                raise ValueError('Maximum 100 profiles')
            if action == 'duplicate' and name in profiles:
                raise ValueError('Choose a new profile name for the duplicate')
            profiles[name] = self.definition.validate(body.get('config', self.config))
            document['selected'] = name
        elif action == 'defaults':
            profiles[name] = copy.deepcopy(self.definition.default)
            document['selected'] = name
        elif name not in profiles:
            raise ValueError('Profile not found')
        elif action == 'select':
            document['selected'] = name
        elif action == 'delete':
            if len(profiles) <= 1:
                raise ValueError('Keep at least one profile')
            del profiles[name]
            if document['selected'] == name:
                document['selected'] = next(iter(profiles))
        elif action == 'rename':
            new = self.profile_name(body.get('new_name'))
            if new in profiles:
                raise ValueError('The new profile name already exists')
            profiles[new] = profiles.pop(name)
            if document['selected'] == name:
                document['selected'] = new
        else:
            raise ValueError('Unknown profile action')
        self.save(document)
        return copy.deepcopy(document)


# --- Samples and statistics ---------------------------------------------------------

@dataclass
class Observation:
    """One acquisition result. Values that were not obtained are absent, never estimated."""
    source: str
    probe: str = ''
    ok: bool = True
    error: str | None = None
    timeout: bool = False
    elapsed_ms: float | None = None
    values: dict = field(default_factory=dict)
    links: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    source_timestamp: str | None = None
    freshness: str = 'unknown'

    def fail(self, error, elapsed_ms=None):
        self.ok, self.elapsed_ms = False, elapsed_ms
        self.error = str(error) or type(error).__name__
        self.timeout = isinstance(error, (TimeoutError, HATimeout)) or 'timeout' in self.error.lower() \
            or 'timed out' in self.error.lower()
        if isinstance(error, (HAUnavailable, InfrastructureError)):
            self.source, self.timeout = INFRASTRUCTURE, False


def quantiles(values):
    if not values:
        return {}
    result = {}
    for name, fraction in [('median_latency', .5), ('p90', .9), ('p95', .95), ('p99', .99)]:
        position = (len(values)-1)*fraction
        low, high = math.floor(position), math.ceil(position)
        result[name] = values[low]+(values[high]-values[low])*(position-low)
    return result


class ProtocolAnalyzer(Analyzer):
    """Add declarative aggregates to the shared request and link statistics."""

    def __init__(self, window, threshold, metrics):
        super().__init__(window, threshold)
        self.metrics = metrics
        self.aggregates = {source: Moments() for item in metrics.values()
                           if item['stat'] for source in item['stat'][1:]}

    def add(self, row):
        if row.get('warmup'):
            return
        super().add(row)
        for source, moments in self.aggregates.items():
            value = row.get('values', {}).get(source)
            value = float(value) if isinstance(value, bool) else number(value)
            if value is not None:
                moments.add(value)

    def aggregate(self, operation, *sources):
        first = self.aggregates[sources[0]]
        if not first.n:
            return None
        if operation == 'loss':
            sent, received = first.mean*first.n, self.aggregates[sources[1]]
            return 100*(sent-received.mean*received.n)/sent if sent else None
        return {'mean': first.mean, 'minimum': first.minimum, 'maximum': first.maximum,
                'std': first.std, 'sum': first.mean*first.n, 'percent': 100*first.mean}[operation]

    def summary(self, now=None, quantiles=None):
        result = super().summary(now, quantiles)
        for key, item in self.metrics.items():
            if item['stat']:
                result[key] = self.aggregate(*item['stat'])
        for name, moments in self.links.items():
            result['links'][name]['mean_rssi'] = moments.mean if moments.n else None
        return result

    def rolling(self):
        recent = ProtocolAnalyzer(max(2, len(self.window)), self.threshold, self.metrics)
        for row in self.window:
            recent.add(row)
        durations = sorted(row['elapsed_ms'] for row in self.window
                           if row.get('ok') and row.get('source') == ACTIVE
                           and row.get('elapsed_ms') is not None)
        return recent.summary(quantiles=quantiles(durations))


class Driver:
    """Interface implemented by each protocol."""
    definition = None

    async def discover(self, config):
        raise NotImplementedError

    async def prepare(self, devices, config):
        """Validate and reserve resources. Raise ValueError when acquisition is not possible."""

    async def observe(self, device, config, diagnostics):
        raise NotImplementedError

    def resumed(self):
        """Discard partial observation windows after a pause."""

    async def release(self):
        """Free resources reserved by prepare()."""

    async def close(self):
        """Free every resource when the app stops."""

    def capabilities(self, device, config):
        """Return {metric: (status, reason, source)} overrides for this device."""
        return {}

    async def environment(self, config):
        return []

    async def catalog(self, device_id, live, config):
        return dict(source='none', note='', operations=[])

    async def execute(self, device_id, operation, parameters, timeout, config):
        raise ValueError('This protocol has no manual operations')

    def report(self, device, config):
        result = {}
        overrides = self.capabilities(device, config)
        for key, item in self.definition.metrics.items():
            if item['unavailable']:
                status, reason = item['unavailable']
                source = 'Additional instrumentation'
            else:
                status, reason, source = overrides.get(
                    key, ('supported', item['explanation'], 'Application analyzer'))
            result[key] = dict(status=status, reason=reason, source=source, scope='device')
        return result


class ProtocolManager:
    def __init__(self, driver, db, config_path, guard=None):
        self.driver, self.definition = driver, driver.definition
        self.storage = Storage(db)
        self.config = ProfileStore(config_path, self.definition)
        self.guard = guard or (lambda devices, config=None: None)
        self.siblings = []
        self.run = self.task = None
        self.buffer = deque(maxlen=2000)
        self.analyzers, self.devices = {}, {}
        self.gate = asyncio.Event()
        self.gate.set()
        self.start_lock, self.operation_lock = asyncio.Lock(), asyncio.Lock()
        self.reserved, self.origin, self.paused_total, self.paused_at = 0, 0.0, 0.0, None
        self.infrastructure_down = False
        self.operation_device = None

    @property
    def protocol(self):
        return self.definition.protocol

    @property
    def active(self):
        return self.run is not None and self.run['state'] in ('Starting', 'Running', 'Paused')

    def elapsed(self):
        if not self.run:
            return 0
        if not self.active:
            return self.run.get('elapsed_s', 0)
        now = self.paused_at if self.paused_at is not None else time.monotonic()
        return max(0, now-self.origin-self.paused_total)

    def new_analyzer(self, config):
        return ProtocolAnalyzer(config['rolling_window'], config['failure_threshold'],
                                self.definition.metrics)

    # Lifecycle ----------------------------------------------------------------------

    async def startup(self, app):
        checkpoint = self.storage.last_checkpoint()
        self.storage.recover()
        config = self.config.config
        self.storage.retention(config['retention_days'])
        if checkpoint.get('active'):
            self.storage.checkpoint(dict(active=False, id=checkpoint.get('id')))
            if config['auto_resume']:
                self.task = asyncio.create_task(self._auto_resume(config, checkpoint.get('id')))

    async def _auto_resume(self, config, previous):
        """Home Assistant can start after this app, so retry briefly without blocking startup."""
        for attempt in range(6):
            if self.run is not None:
                return  # The user already started or loaded a run.
            try:
                await self.start(config, resumed_from=previous)
                return
            except Exception as error:
                self.config.error = 'Auto Resume failed: '+(str(error) or type(error).__name__)
                LOG.warning('auto_resume_failed %s attempt=%s', self.protocol, attempt+1)
                await asyncio.sleep(10)

    async def shutdown(self, app):
        if self.active:
            await self.stop('Application shutdown', preserve_checkpoint=True)
        elif self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.driver.close()

    async def start(self, config, resumed_from=None):
        async with self.start_lock:
            if self.active:
                raise ValueError('An experiment of this protocol is already active')
            if self.operation_lock.locked():
                raise ValueError('A manual operation of this protocol is in progress')
            config = self.definition.validate(config)
            if not config['device_ids']:
                raise ValueError('Select at least one device')
            known = {device['id']: device for device in await self.driver.discover(config)}
            missing = [i for i in config['device_ids'] if i not in known]
            if missing:
                raise ValueError('Selected devices are not in the current inventory: '+', '.join(missing))
            selected = [known[i] for i in config['device_ids']]
            self.guard(selected, config)
            try:
                await self.driver.prepare(selected, config)
                # Preparation waits on external systems, so check the exclusivity rules again.
                self.guard(selected, config)
            except BaseException:
                await self.driver.release()
                raise
            self.devices = {device['id']: device for device in selected}
            concurrent = [m.protocol for m in self.siblings if m is not self and m.active]
            self.run = dict(
                id=uuid.uuid4().hex, protocol=self.protocol, application_version=VERSION,
                schema_version=SCHEMA_VERSION, name=config['name'], description=config['description'],
                started_at=utc(), state='Starting', configuration=config,
                initial_configuration=copy.deepcopy(config), devices=selected,
                capabilities={d['id']: self.driver.report(d, config) for d in selected},
                resumed_from=resumed_from, concurrent_protocols=concurrent, elapsed_s=0,
                recorded=config['record'], recorded_samples=0, acquired_samples=0,
                infrastructure_failures=0)
            self.buffer.clear()
            self.analyzers = {device_id: self.new_analyzer(config) for device_id in self.devices}
            self.reserved, self.paused_total, self.paused_at = 0, 0.0, None
            self.infrastructure_down = False
            self.origin = time.monotonic()
            self.gate.set()
            self.storage.save_run(self.run)
            self.storage.checkpoint(dict(active=True, id=self.run['id']))
            self.storage.event(self.run['id'], 'start', 'Experiment started',
                               dict(resumed_from=resumed_from, concurrent_protocols=concurrent))
            self._tell_siblings('started')
            self.task = asyncio.create_task(self.execute())
            LOG.info('experiment_started %s %s devices=%s',
                     self.protocol, self.run['id'], len(selected))
            return self.run

    def _tell_siblings(self, action):
        """Record overlapping runs, because shared 2.4 GHz traffic can affect the results."""
        for manager in self.siblings:
            if manager is not self and manager.active:
                manager.storage.event(manager.run['id'], 'concurrency',
                                      f'{self.definition.title} experiment {action}',
                                      dict(protocol=self.protocol, run=self.run['id']))

    async def execute(self):
        config, run = self.run['configuration'], self.run
        workers, outcome, error = [], 'Completed', None
        try:
            run['state'] = 'Running'
            self.storage.save_run(run)
            semaphore = asyncio.Semaphore(config['concurrency'] if config['allow_concurrent'] else 1)
            workers = [asyncio.create_task(self.collect(device, semaphore))
                       for device in self.devices.values()]
            while self.active:
                await asyncio.sleep(.05)
                for worker in workers:
                    if worker.done() and not worker.cancelled() and worker.exception():
                        raise worker.exception()
                if all(worker.done() for worker in workers):
                    break
                if config['termination'] == 'automatic' and config['limit_kind'] == 'time' \
                        and self.elapsed() >= config['duration_minutes']*60:
                    break
        except asyncio.CancelledError:
            outcome = 'Stopped'
            raise
        except Exception as failure:
            outcome, error = 'Error', str(failure) or type(failure).__name__
            LOG.exception('experiment_failed %s', self.protocol)
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            await self.finalize(run, outcome, error)

    async def finalize(self, run, outcome, error=None):
        elapsed = self.elapsed()
        if run['state'] in ('Starting', 'Running', 'Paused'):
            run['state'] = outcome
        run.update(elapsed_s=elapsed, finished_at=utc(), error=error)
        self.storage.save_run(run)
        self.storage.event(run['id'], 'end', 'Experiment '+run['state'], dict(error=error))
        self.storage.checkpoint(dict(active=False, id=run['id']))
        self.storage.retention(run['configuration']['retention_days'], run['id'])
        self._tell_siblings('ended')
        try:
            await self.driver.release()
        except Exception:
            LOG.exception('driver_release_failed %s', self.protocol)

    async def stop(self, reason='Stopped by user', preserve_checkpoint=False):
        if not self.active:
            return
        run = self.run
        run.update(elapsed_s=self.elapsed(), end_reason=reason, state='Stopped')
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if 'finished_at' not in run:
            # A task canceled before its first step never reaches its own cleanup.
            await self.finalize(run, 'Stopped')
        if preserve_checkpoint:
            self.storage.checkpoint(dict(active=True, id=self.run['id']))

    def pause(self):
        if not self.active or self.run['state'] == 'Paused':
            raise ValueError('No running experiment to pause')
        self.paused_at = time.monotonic()
        self.run['state'] = 'Paused'
        self.gate.clear()
        self.storage.save_run(self.run)
        self.storage.event(self.run['id'], 'pause', 'Acquisition paused; in-flight probes may finish')

    def resume(self):
        if not self.active or self.run['state'] != 'Paused':
            raise ValueError('Experiment is not paused')
        self.paused_total += time.monotonic()-self.paused_at
        self.paused_at = None
        self.run['state'] = 'Running'
        self.driver.resumed()
        self.gate.set()
        self.storage.save_run(self.run)
        self.storage.event(self.run['id'], 'resume', 'Acquisition resumed')

    # Acquisition --------------------------------------------------------------------

    def limit_reached(self, config):
        if self.reserved >= config['max_samples']:
            return True
        return config['termination'] == 'automatic' and config['limit_kind'] == 'samples' \
            and self.reserved >= config['count']

    async def wait_until(self, due):
        """Wait for the due time. Return False when a pause interrupted the schedule."""
        uninterrupted = True
        while True:
            if not self.gate.is_set():
                uninterrupted = False
                await self.gate.wait()
            remaining = due-time.monotonic()
            if remaining <= 0 or not uninterrupted:
                return uninterrupted
            await asyncio.sleep(min(remaining, .25))

    async def collect(self, device, semaphore):
        config = self.run['configuration']
        due, last_started, last_diagnostics, sequence = time.monotonic(), None, -math.inf, 0
        while self.active:
            if not await self.wait_until(due):
                due, last_started = time.monotonic(), None
            async with semaphore:
                if not self.gate.is_set():
                    continue
                if not self.active or self.limit_reached(config):
                    return
                self.reserved += 1
                sequence += 1
                started = time.monotonic()
                diagnostics = started-last_diagnostics >= config['radio_interval']
                if diagnostics:
                    last_diagnostics = started
                observation = await self.driver.observe(device, config, diagnostics)
                self.store(self.row(
                    device['id'], observation, sequence,
                    started-last_started if last_started is not None else None,
                    max(0, (started-due)*1000)))
            last_started = started
            due = max(due+config['interval'], time.monotonic())

    def row(self, device_id, observation, sequence, interval, delay):
        config, metrics = self.run['configuration'], self.definition.metrics
        now, offset = utc(), self.elapsed()
        enabled = set(config['metrics'])
        # Aggregates are computed from per-sample values, so keep the values they depend on.
        required = {source for key in enabled if metrics[key]['stat'] for source in metrics[key]['stat'][1:]}
        values = {key: value for key, value in observation.values.items() if key in enabled | required}
        for key in enabled:
            if metrics[key]['link'] and observation.links:
                values[key] = [dict(link=link['neighbor'], value=link.get(metrics[key]['link']))
                               for link in observation.links]
        source = observation.probe or observation.source
        sample_age = age_seconds(observation.source_timestamp) if observation.source_timestamp else None
        measurements = [dict(
            acquisition_timestamp=now, source_timestamp=observation.source_timestamp,
            sample_age_s=sample_age, source=source, node_id=device_id, metric_id=key,
            unit=metrics[key]['unit'], value=value,
            validity='valid' if value is not None else 'unavailable',
            freshness=observation.freshness, kind=metrics[key]['kind'], scope='device')
            for key, value in values.items() if key in metrics]
        return dict(
            timestamp=now, source_timestamp=observation.source_timestamp, node_id=device_id,
            sequence=sequence, offset_s=offset, source=observation.source,
            freshness=observation.freshness, warmup=offset < config['warmup_seconds'],
            ok=observation.ok, timeout=observation.timeout, elapsed_ms=observation.elapsed_ms,
            actual_interval_s=interval, scheduling_delay_ms=delay, error=observation.error,
            neighbors=observation.links, values=values, measurements=measurements,
            raw={'probe': observation.probe, **observation.raw},
            conditions=copy.deepcopy(config['conditions']))

    def store(self, row):
        run = self.run
        run['acquired_samples'] += 1
        self.buffer.append(row)
        self.analyzers[row['node_id']].add(row)
        if run['configuration']['record']:
            self.storage.add(run['id'], row)
            run['recorded_samples'] += 1
        down = row['source'] == INFRASTRUCTURE
        if down:
            run['infrastructure_failures'] += 1
        if down != self.infrastructure_down:
            self.infrastructure_down = down
            text = 'Infrastructure unavailable; affected samples are excluded from device statistics' \
                if down else 'Infrastructure available again'
            self.storage.event(run['id'], 'infrastructure', text,
                               dict(error=row['error'], node_id=row['node_id']))

    # Views --------------------------------------------------------------------------

    def summaries(self, run_id=None):
        run_id = run_id or (self.run or {}).get('id')
        if not run_id:
            return {}
        if self.run and run_id == self.run['id']:
            analyzers, offset = self.analyzers, self.elapsed()
        else:
            run = self.storage.run(run_id)
            if not run:
                return {}
            analyzers = self.replay(run)
            offset = run.get('elapsed_s', 0)
        return {device_id: dict(cumulative=analyzer.summary(
                    offset, self.storage.quantiles(run_id, device_id)), rolling=analyzer.rolling())
                for device_id, analyzer in analyzers.items()}

    def replay(self, run):
        analyzers = {d['id']: self.new_analyzer(run['configuration']) for d in run['devices']}
        for row in self.storage.rows(run['id']):
            analyzers[row['node_id']].add(row)
        return analyzers

    def snapshot(self):
        run, latest = self.run, {row['node_id']: row for row in self.buffer}
        # Raw responses and measurement metadata are large. The live view needs only the latest ones.
        samples = [{key: value for key, value in row.items()
                    if key not in ('raw', 'measurements', 'conditions')} for row in self.buffer]
        return dict(
            run={**run, 'elapsed_s': self.elapsed()} if run else None, samples=samples, latest=latest,
            statistics=self.summaries(), storage=self.storage.usage(), buffer_limit=self.buffer.maxlen,
            events=self.storage.events(run['id'])[-200:] if run else [],
            operation_running=self.operation_lock.locked())

    def load(self, run_id):
        if self.active:
            raise ValueError('Stop the current experiment before loading history')
        run = self.storage.run(run_id)
        if not run:
            raise ValueError('Experiment not found')
        self.analyzers = self.replay(run)
        self.buffer = deque(self.storage.rows(run_id, self.buffer.maxlen), maxlen=self.buffer.maxlen)
        self.run = run

    def clear(self):
        self.run, self.analyzers = None, {}
        self.buffer.clear()

    def delete(self, run_id):
        current = self.run is not None and self.run['id'] == run_id
        if current and self.active:
            raise ValueError('Stop the experiment before deleting it')
        if not self.storage.run(run_id):
            raise ValueError('Experiment not found')
        self.storage.delete(run_id)
        if current:
            self.clear()

    def set_conditions(self, conditions):
        if not self.active:
            raise ValueError('No active experiment')
        self.definition.validate({**self.run['configuration'], 'conditions': conditions})
        self.run['configuration']['conditions'] = copy.deepcopy(conditions)
        self.storage.event(self.run['id'], 'conditions', 'Experimental conditions changed', conditions)
        self.storage.save_run(self.run)

    def add_event(self, text):
        if not self.run:
            raise ValueError('Start or load an experiment first')
        text = str(text or '').strip()
        if not 0 < len(text) <= 4000:
            raise ValueError('Event text must be 1-4000 characters')
        self.storage.event(self.run['id'], 'manual', text)

    def export(self, run_id, kind):
        run = self.storage.run(run_id)
        if not run:
            raise ValueError('Experiment not found')
        rows = list(self.storage.rows(run_id))
        if kind == 'csv':
            return csv_text(rows).encode(), 'text/csv'
        package = dict(
            experiment=run, aggregated_statistics=self.summaries(run_id),
            events=self.storage.events(run_id),
            configuration=run.get('initial_configuration', run['configuration']),
            devices=run['devices'], capabilities=run['capabilities'],
            metric_definitions=self.definition.metrics)
        manifest = dict(schema_version=SCHEMA_VERSION, application_version=run['application_version'],
                        protocol=self.protocol)
        if kind == 'json':
            return dumps({**manifest, **package, 'raw_measurements': rows}).encode(), 'application/json'
        if kind == 'zip':
            output = io.BytesIO()
            with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
                for name, content in package.items():
                    archive.writestr(name+'.json', dumps(content))
                archive.writestr('measurements.json', dumps(rows))
                archive.writestr('measurements.csv', csv_text(rows))
                archive.writestr('manifest.json', dumps(manifest))
            return output.getvalue(), 'application/zip'
        raise ValueError('Choose CSV, JSON, or ZIP')

    # Manual operations ----------------------------------------------------------------

    async def catalog(self, device_id, live):
        if not live:
            return await self.driver.catalog(device_id, False, self.config.config)
        async with self.exclusive_operation(device_id):
            return await self.driver.catalog(device_id, True, self.config.config)

    @asynccontextmanager
    async def exclusive_operation(self, device_id):
        """Keep manual traffic separate from measurements, as in the Matter workspace."""
        if self.active or self.start_lock.locked():
            raise ValueError('Stop the experiment before sending manual operations.')
        if self.operation_lock.locked():
            raise ValueError('A manual operation is already in progress.')
        self.guard([{'id': device_id}])
        async with self.operation_lock:
            self.operation_device = device_id
            try:
                yield
            finally:
                self.operation_device = None

    async def execute_operation(self, body):
        parameters = body.get('parameters') or {}
        if not isinstance(parameters, dict):
            raise ValueError('Parameters must be a JSON object')
        timeout = number(body.get('timeout', 15))
        if timeout is None or not 1 <= timeout <= 120:
            raise ValueError('Timeout must be 1-120 seconds')
        device_id, operation = str(body.get('id') or ''), str(body.get('operation') or '')
        async with self.exclusive_operation(device_id):
            started = time.monotonic()
            result = await self.driver.execute(
                device_id, operation, parameters, timeout, self.config.config)
            return dict(ok=True, timestamp=utc(), operation=operation, result=result,
                        elapsed_ms=round((time.monotonic()-started)*1000, 1))
