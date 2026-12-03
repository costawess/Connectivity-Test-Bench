"""Add Matter devices with their setup codes, one after another, and remove them.

Commissioning and removal go through the Matter Server, which Home Assistant's Matter integration
follows, so added devices appear in Home Assistant and removed ones disappear from it.
Setup codes are kept in memory only: they are never written to the database or the log, and the
browser receives them masked. A code is forgotten once its device is added or the list is cleared."""
import asyncio, logging, re, time, uuid
from datetime import datetime, timezone
from aiohttp import web
from ha_client import HAError, HAUnavailable

LOG = logging.getLogger('connectivity.commissioning')
COMMISSION_TIMEOUT_S = 300   # Bluetooth, joining Thread, and the interview can take a few minutes.
REMOVE_TIMEOUT_S = 60
NAME_WAIT_S = 60             # How long to wait for Home Assistant to create the device before naming it.
NAME_POLL_S = 2
MAX_CODES = 50
MAX_NAME = 100
ACTIVE = {'running', 'waiting', 'stopping'}

# Verhoeff check digit, used by Matter manual pairing codes.
_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
      [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1], [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
      [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
      [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1], [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]


class Conflict(Exception):
    """The request is valid but cannot run now."""


def utc():
    return datetime.now(timezone.utc).isoformat()


def verhoeff_ok(digits):
    check = 0
    for i, digit in enumerate(reversed(digits)):
        check = _D[check][_P[i % 8][int(digit)]]
    return check == 0


def parse_code(text):
    """Return (kind, code) for a QR code text or a manual pairing code, or raise ValueError."""
    raw = text.strip()
    if raw[:3].upper() == 'MT:':
        payload = raw[3:].upper()
        if not re.fullmatch(r'[0-9A-Z.\-]{19,}', payload):
            raise ValueError('not a valid QR code text (MT: followed by at least 19 letters, digits, "." or "-")')
        return 'qr', 'MT:' + payload
    digits = re.sub(r'[\s\-]', '', raw)
    if not digits.isdigit():
        raise ValueError('enter the QR code text (starting with MT:) or the 11- or 21-digit manual pairing code')
    if len(digits) not in (11, 21):
        raise ValueError(f'a manual pairing code has 11 or 21 digits, not {len(digits)}')
    # The first digit says whether vendor and product IDs follow: 0-3 for 11 digits, 4-7 for 21.
    if (len(digits) == 11 and digits[0] > '3') or (len(digits) == 21 and not '4' <= digits[0] <= '7'):
        raise ValueError('this is not a Matter manual pairing code (wrong first digit)')
    if not verhoeff_ok(digits):
        raise ValueError('the check digit does not match, so a digit is probably mistyped')
    return 'manual', digits


def parse_lines(text):
    """One device per line: a code, optionally followed by a comma, semicolon or tab and a name."""
    items, errors, seen = [], [], set()
    for number, line in enumerate(str(text or '').splitlines(), 1):
        if not line.strip():
            continue
        parts = re.split(r'[,;\t]', line, maxsplit=1)
        code, name = parts[0], (parts[1] if len(parts) > 1 else '').strip()
        try:
            kind, normalized = parse_code(code)
        except ValueError as error:
            errors.append(f'Line {number}: {error}.'); continue
        if normalized in seen:
            errors.append(f'Line {number}: this code is already in the list.'); continue
        if len(name) > MAX_NAME:
            errors.append(f'Line {number}: the name is longer than {MAX_NAME} characters.'); continue
        seen.add(normalized)
        items.append(dict(line=number, kind=kind, code=normalized, name=name or None))
    if not items and not errors:
        errors.append('Enter at least one Matter code.')
    if len(items) > MAX_CODES:
        errors.append(f'At most {MAX_CODES} codes can be added in one run.')
    if errors:
        raise ValueError('\n'.join(errors))
    return items


def mask(code):
    return ('QR code' if code.startswith('MT:') else 'Manual code') + ' ending ' + code[-3:]


def message(error):
    if isinstance(error, TimeoutError):
        return 'No answer from the Matter Server in time. It may still finish: refresh the device list before retrying.'
    return str(error) or type(error).__name__


class Commissioning:
    def __init__(self, rpc, devices, ha, shared, lock):
        self.rpc, self.devices, self.ha, self.shared, self.lock = rpc, devices, ha, shared, lock
        self.job = None; self.task = None; self.proceed = asyncio.Event()

    # State ----------------------------------------------------------------------------------

    def experiment(self):
        if self.shared.get('running') or self.shared.get('framework_active'):
            return 'An experiment is running. Stop it before adding or removing devices, so its measurements are not disturbed.'
        return None

    def active(self):
        return bool(self.job and self.job['state'] in ACTIVE)

    def public(self):
        job = self.job
        if not job:
            return None
        items = [{k: v for k, v in item.items() if k != 'code'} for item in job['items']]
        counts = {}
        for item in items:
            counts[item['state']] = counts.get(item['state'], 0) + 1
        return dict(id=job['id'], state=job['state'], options=job['options'], started_at=job['started_at'],
                    finished_at=job['finished_at'], stop_requested=job['stop'], items=items, counts=counts,
                    retryable=sum(1 for item in job['items'] if item['state'] in ('failed', 'cancelled') and item.get('code')))

    async def overview(self):
        nodes, info = await self.rpc('get_nodes', include_server_info=True)
        try:
            known = {d['id']: d for d in await self.devices()}
        except Exception as error:  # Names are optional; the node list still allows removal.
            LOG.warning('device_names_failed %s', error); known = {}
        listed = []
        for node in nodes or []:
            node_id = str(node.get('node_id'))
            device = known.get(node_id, {})
            listed.append(dict(id=node_id, name=device.get('name') or f'Node {node_id}', area=device.get('area'),
                               manufacturer=device.get('manufacturer'), product=device.get('product_name'),
                               available=node.get('available'), thread=device.get('thread'),
                               interviewed=bool(device)))
        listed.sort(key=lambda d: int(d['id']) if d['id'].isdigit() else 0)
        threads, thread_error = None, None
        try:
            threads = [dict(id=d.get('dataset_id'), name=d.get('network_name'), channel=d.get('channel'), preferred=bool(d.get('preferred')))
                       for d in (await self.ha.call('thread/list_datasets', timeout=10)).get('datasets', [])]
        except (HAError, HAUnavailable, AttributeError, TypeError) as error:
            thread_error = str(error) or type(error).__name__
        server = dict(bluetooth=(info or {}).get('bluetooth_enabled'), thread_set=(info or {}).get('thread_credentials_set'),
                      wifi_set=(info or {}).get('wifi_credentials_set'), sdk_version=(info or {}).get('sdk_version'))
        return dict(server=server, thread_networks=threads, thread_error=thread_error, devices=listed, job=self.public(),
                    experiment=self.experiment(), command_busy=self.lock.locked())

    # Adding devices -------------------------------------------------------------------------

    async def start(self, text, network_only=None, confirm_each=False, continue_on_error=True):
        if self.active():
            raise Conflict('Devices are already being added. Stop that run or wait for it to finish.')
        if blocked := self.experiment():
            raise Conflict(blocked)
        items = parse_lines(text)
        if network_only is None:  # Without Bluetooth only devices already on the network can be found.
            _, info = await self.rpc('get_nodes', include_server_info=True)
            network_only = not (info or {}).get('bluetooth_enabled')
        return self.launch([dict(line=i['line'], kind=i['kind'], code=i['code'], name=i['name']) for i in items],
                           dict(network_only=bool(network_only), confirm_each=bool(confirm_each), continue_on_error=bool(continue_on_error)))

    def launch(self, codes, options):
        items = [dict(index=n, line=c['line'], label=mask(c['code']), name=c['name'], code=c['code'], state='queued',
                      node_id=None, error=None, named=None, name_error=None, started_at=None, duration_s=None) for n, c in enumerate(codes, 1)]
        self.job = dict(id=uuid.uuid4().hex, state='running', options=options, started_at=utc(), finished_at=None, stop=False, items=items)
        self.proceed.clear()
        self.task = asyncio.create_task(self.run(self.job))
        LOG.info('commissioning_started devices=%d network_only=%s', len(items), options['network_only'])
        return self.public()

    async def run(self, job):
        try:
            for position, item in enumerate(job['items']):
                if job['stop']:
                    item['state'] = 'cancelled'; continue
                if job['options']['confirm_each'] and position:
                    item['state'] = 'waiting'; job['state'] = 'waiting'; self.proceed.clear()
                    await self.proceed.wait()
                    if job['stop']:
                        item['state'] = 'cancelled'; continue
                    job['state'] = 'running'
                await self.commission(job, item)
                if item['state'] == 'failed' and not job['options']['continue_on_error']:
                    job['stop'] = True
        finally:
            for item in job['items']:
                if item['state'] in ('queued', 'waiting'):
                    item['state'] = 'cancelled'
            job['state'] = 'finished'; job['finished_at'] = utc()
            LOG.info('commissioning_finished added=%d failed=%d', sum(i['state'] == 'added' for i in job['items']),
                     sum(i['state'] == 'failed' for i in job['items']))

    async def commission(self, job, item):
        item['started_at'] = utc(); started = time.monotonic()
        if blocked := self.experiment():
            item.update(state='failed', error=blocked); return
        item['state'] = 'commissioning'
        info = None
        try:
            async with self.lock:  # No manual command, experiment start, or removal while a device joins.
                node, info = await self.rpc('commission_with_code', {'code': item['code'], 'network_only': job['options']['network_only']},
                                            timeout=COMMISSION_TIMEOUT_S, include_server_info=True)
            node_id = node.get('node_id') if isinstance(node, dict) else None
            item.update(state='added', node_id=None if node_id is None else str(node_id), code=None)  # The code is not needed again.
            LOG.info('commissioning_added node=%s', node_id)
        except asyncio.CancelledError:
            item.update(state='failed', error='The app stopped during commissioning.'); raise
        except Exception as error:
            item.update(state='failed', error=message(error).replace(item['code'], item['label']))
            LOG.warning('commissioning_failed item=%d', item['index'])  # The error text can include the code, so it is not logged.
        finally:
            item['duration_s'] = round(time.monotonic() - started, 1)
        if item['state'] == 'added' and item['name'] and item['node_id'] is not None:
            await self.name(item, (info or {}).get('compressed_fabric_id'))

    async def name(self, item, fabric):
        """Set the Home Assistant device name once the Matter integration has created the device."""
        if fabric is None:
            item.update(named=False, name_error='The Matter Server did not report its fabric, so the device could not be found in Home Assistant.'); return
        identifier = f'deviceid_{int(fabric):016X}-{int(item["node_id"]):016X}-MatterNodeDevice'
        item['state'] = 'naming'
        deadline = time.monotonic() + NAME_WAIT_S
        try:
            while True:
                devices = await self.ha.call('config/device_registry/list')
                device = next((d for d in devices if any(list(i) == ['matter', identifier] for i in d.get('identifiers', []))), None)
                if device:
                    await self.ha.call('config/device_registry/update', device_id=device['id'], name_by_user=item['name'])
                    item['named'] = True; break
                if time.monotonic() >= deadline:
                    item.update(named=False, name_error=f'Home Assistant did not show the device within {NAME_WAIT_S} s. Rename it there.'); break
                await asyncio.sleep(NAME_POLL_S)
        except (HAError, HAUnavailable) as error:
            item.update(named=False, name_error='Home Assistant could not be updated: ' + (str(error) or type(error).__name__))
        finally:
            item['state'] = 'added'

    def resume(self):
        if not self.job or self.job['state'] != 'waiting':
            raise Conflict('The run is not waiting for you.')
        self.proceed.set()

    def stop(self):
        if not self.active():
            raise Conflict('No devices are being added.')
        self.job['stop'] = True
        if self.job['state'] == 'running':
            self.job['state'] = 'stopping'  # The current device cannot be interrupted; the run stops after it.
        self.proceed.set()

    def retry(self):
        if self.active():
            raise Conflict('Wait for the current run to finish.')
        if blocked := self.experiment():
            raise Conflict(blocked)
        codes = [i for i in (self.job or {}).get('items', []) if i['state'] in ('failed', 'cancelled') and i.get('code')]
        if not codes:
            raise Conflict('There is nothing to retry.')
        return self.launch(codes, self.job['options'])

    def clear(self):
        if self.active():
            raise Conflict('Stop the run before clearing the list.')
        self.job = None  # Also forgets the remaining codes.

    # Thread network and removal -------------------------------------------------------------

    async def use_thread_network(self, dataset_id=None):
        """Give the Matter Server Home Assistant's Thread network, so new Thread devices can join it."""
        datasets = (await self.ha.call('thread/list_datasets', timeout=10)).get('datasets', [])
        chosen = next((d for d in datasets if d.get('dataset_id') == dataset_id), None) if dataset_id else \
            next((d for d in datasets if d.get('preferred')), None)
        if not chosen:
            raise ValueError('Home Assistant has no preferred Thread network.' if not dataset_id else 'That Thread network was not found.')
        tlv = (await self.ha.call('thread/get_dataset_tlv', timeout=10, dataset_id=chosen['dataset_id'])).get('tlv')
        if not tlv:
            raise ValueError('Home Assistant did not return the Thread network credentials.')
        await self.rpc('set_thread_dataset', {'dataset': tlv})  # The credentials are never logged or returned.
        LOG.info('thread_dataset_set network=%s', chosen.get('network_name'))
        return dict(name=chosen.get('network_name'), channel=chosen.get('channel'))

    async def remove(self, node_id):
        if blocked := self.experiment():
            raise Conflict(blocked)
        if self.lock.locked():
            raise Conflict('A device is being added or a command is in progress. Try again when it finishes.')
        async with self.lock:
            nodes = await self.rpc('get_nodes')
            node = next((n for n in nodes or [] if str(n.get('node_id')) == str(node_id)), None)
            if node is None:
                raise LookupError(f'Node {node_id} is not on the Matter Server.')
            await self.rpc('remove_node', {'node_id': int(node['node_id'])}, timeout=REMOVE_TIMEOUT_S)
        LOG.info('node_removed node=%s available=%s', node_id, node.get('available'))
        return dict(node_id=str(node_id), was_available=node.get('available'))

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass


def install(app, rpc, devices, ha, shared, lock):
    commissioning = Commissioning(rpc, devices, ha, shared, lock)

    async def overview(request):
        try:
            return web.json_response(await commissioning.overview())
        except Exception as error:
            LOG.warning('commissioning_overview_failed %s', error)
            return web.json_response({'error': 'The Matter Server is unavailable: ' + message(error)}, status=502)

    async def action(request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError('Expected a JSON object')
            kind = body.get('action')
            if kind == 'start':
                network_only = body.get('network_only')
                if network_only is not None and not isinstance(network_only, bool):
                    raise ValueError('network_only must be true, false, or null')
                result = await commissioning.start(body.get('codes'), network_only, body.get('confirm_each') is True,
                                                   body.get('continue_on_error') is not False)
                return web.json_response({'job': result})
            if kind in ('continue', 'stop', 'retry', 'clear'):
                result = {'continue': commissioning.resume, 'stop': commissioning.stop, 'retry': commissioning.retry,
                          'clear': commissioning.clear}[kind]()
                return web.json_response({'job': result if kind == 'retry' else commissioning.public()})
            if kind == 'thread':
                return web.json_response({'thread': await commissioning.use_thread_network(body.get('dataset_id'))})
            if kind == 'remove':
                if body.get('confirm') is not True:
                    raise ValueError('Removal must be confirmed')
                node_id = str(body.get('node_id', ''))
                if not node_id.isdigit():
                    raise ValueError('node_id must be a node number')
                return web.json_response({'removed': await commissioning.remove(node_id)})
            raise ValueError('Unknown action')
        except Conflict as error:
            return web.json_response({'error': str(error)}, status=409)
        except LookupError as error:
            return web.json_response({'error': str(error)}, status=404)
        except ValueError as error:
            return web.json_response({'error': str(error)}, status=400)
        except (HAError, HAUnavailable) as error:
            return web.json_response({'error': 'Home Assistant: ' + (str(error) or type(error).__name__)}, status=502)
        except Exception as error:
            LOG.warning('commissioning_action_failed %s', type(error).__name__)
            return web.json_response({'error': message(error)}, status=502)

    async def cleanup(app):
        await commissioning.close()
    app.router.add_get('/api/matter/commissioning', overview)
    app.router.add_post('/api/matter/commissioning', action)
    app.on_cleanup.append(cleanup)
    return commissioning
