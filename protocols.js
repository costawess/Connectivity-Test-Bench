/* Protocol selector and the Bluetooth, Zigbee, and Wi-Fi workspaces.
   This file runs after help.js and framework.js, because help.js labels the static Matter page. */
(() => {
'use strict';
const help = window.AppHelp, charts = window.FrameworkCharts;
const SVG = 'http://www.w3.org/2000/svg';
const PROTOCOLS = [['matter', 'Matter / Thread'], ['bluetooth', 'Bluetooth / BLE'], ['zigbee', 'Zigbee'], ['wifi', 'Wi-Fi']];
const ACTIVE_STATES = ['Starting', 'Running', 'Paused'];
let counter = 0;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== null && text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function input(type) { const node = el('input'); node.type = type; return node; }
function fill(select, options) {
  const previous = select.value;
  select.replaceChildren(...options.map(([value, label]) => {
    const option = el('option', label); option.value = value; return option;
  }));
  if (options.some(([value]) => value === previous)) select.value = previous;
}
function info(title, ...text) { return help.button([title, ...text]); }
function field(label, node, ...explanation) {
  const wrapper = el('div', null, 'help-field'), heading = el('div', null, 'field-heading'), caption = el('label', label);
  if (!node.id) node.id = 'protocol-field-' + (++counter);
  caption.htmlFor = node.id;
  heading.append(caption);
  if (explanation.length) heading.append(info(label, ...explanation));
  wrapper.append(heading, node);
  return wrapper;
}
function format(value, unit = '') {
  if (value === null || value === undefined || value === '') return 'N/A';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (typeof value === 'number') return Number(value.toFixed(3)) + (unit ? ' ' + unit : '');
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}
function localTime(value) {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toLocaleString('en-GB') : 'Date unavailable';
}
function table(columns, rows) {
  const scroll = el('div', null, 'table-scroll'), node = el('table'), head = el('thead'), body = el('tbody'), top = el('tr');
  for (const column of columns) { const cell = el('th', column); cell.scope = 'col'; top.append(cell); }
  head.append(top);
  for (const row of rows) {
    const line = el('tr');
    for (const value of row) line.append(value instanceof Node ? value : el('td', format(value)));
    body.append(line);
  }
  node.append(head, body); scroll.append(node);
  return scroll;
}
async function request(path, body) {
  const response = await fetch('api/protocol/' + path, body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  let data;
  try { data = await response.json(); } catch { throw Error('The app returned an invalid response (HTTP ' + response.status + ')'); }
  if (!response.ok) throw Error(data.error || 'HTTP ' + response.status);
  return data;
}
function svgNode(tag, attributes, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}
/* Draw links between named nodes. Edges are [from, to, relationship, quality]. */
function networkMap(edges) {
  const names = [...new Set(edges.flatMap(edge => edge.slice(0, 2).map(String)))].slice(0, 80);
  const radius = Math.max(120, names.length * 9), width = radius * 2 + 440, height = radius * 2 + 80;
  const svg = svgNode('svg', {viewBox: `0 0 ${width} ${height}`, role: 'img', class: 'protocol-map',
    'aria-label': 'Reported network links. The same links are listed in the table.'});
  const points = new Map(names.map((name, index) => {
    const angle = 2 * Math.PI * index / names.length - Math.PI / 2;
    return [name, {x: width / 2 + radius * Math.cos(angle), y: height / 2 + radius * Math.sin(angle), angle}];
  }));
  for (const [from, to, relationship, quality] of edges) {
    const a = points.get(String(from)), b = points.get(String(to));
    if (!a || !b) continue;
    const line = svgNode('line', {x1: a.x, y1: a.y, x2: b.x, y2: b.y});
    if (Number.isFinite(quality)) line.setAttribute('stroke-opacity', String(.25 + .75 * Math.min(1, Math.max(0, quality / 255))));
    line.append(svgNode('title', {}, `${from} to ${to} | ${relationship || 'Link'} | LQI ${format(quality)}`));
    svg.append(line);
  }
  for (const [name, point] of points) {
    const right = Math.cos(point.angle) >= 0;
    svg.append(svgNode('circle', {cx: point.x, cy: point.y, r: 6}), svgNode('text', {
      x: point.x + (right ? 11 : -11), y: point.y + 4, 'text-anchor': right ? 'start' : 'end'},
      name.length > 28 ? name.slice(0, 27) + '…' : name));
  }
  return svg;
}
/* Show nominal 2.4 GHz channel positions. */
function spectrum(bands) {
  const low = 2400, high = 2485, left = 24, right = 890, row = 26;
  const svg = svgNode('svg', {viewBox: `0 0 900 ${bands.length * row + 34}`, role: 'img', class: 'protocol-spectrum',
    'aria-label': 'Nominal 2.4 GHz channels. The same values are listed in the table.'});
  const x = frequency => left + (Math.max(low, Math.min(high, frequency)) - low) / (high - low) * (right - left);
  for (let frequency = 2400; frequency <= 2480; frequency += 10) {
    svg.append(svgNode('line', {x1: x(frequency), x2: x(frequency), y1: 0, y2: bands.length * row + 8}));
    svg.append(svgNode('text', {x: x(frequency), y: bands.length * row + 26, 'text-anchor': 'middle'}, frequency));
  }
  bands.forEach((band, index) => {
    const start = x(band.low_mhz), end = x(band.high_mhz), onLeft = end > 600;
    const kind = {'802.15.4': 'mesh', 'Wi-Fi': 'wifi', BLE: 'ble'}[band.technology];
    svg.append(svgNode('rect', {x: start, y: index * row + 4, width: Math.max(3, end - start), height: row - 8, rx: 3, class: kind}));
    svg.append(svgNode('text', {x: onLeft ? start - 8 : end + 8, y: index * row + 18,
      'text-anchor': onLeft ? 'end' : 'start'}, `${band.label}, channel ${band.channel}`));
  });
  return svg;
}

class Workspace {
  constructor(protocol, panel) {
    Object.assign(this, {protocol, panel, config: null, definition: null, document: null, devices: [], capabilities: {},
      status: null, history: [], catalog: null, visible: false, tab: 'experiment', polling: false, frozen: false,
      renderKey: '', view: {scale: 1, offset: 0}, openSections: new Map(), disposers: [], saveChain: Promise.resolve(),
      saveTimer: null, conditionTimer: null, catalogRequest: 0, sending: false, loaded: false});
  }
  api(operation, body) { return request(this.protocol + '/' + operation, body); }
  get running() { return ACTIVE_STATES.includes(this.status?.run?.state); }
  async perform(action) {
    try { this.notice.textContent = ''; await action(); } catch (error) { this.notice.textContent = error.message; }
  }
  button(label, explanation, action, parent) {
    const button = el('button', label);
    button.type = 'button';
    button.addEventListener('click', () => this.perform(action));
    parent.append(button);
    help.action(button, [label, explanation]);
    return button;
  }
  section(parent, title, explanation, open = false) {
    const details = el('details', null, 'protocol-section'), body = el('div', null, 'protocol-section-body');
    const heading = el('div', null, 'section-info');
    heading.append(info(title, explanation));
    body.append(heading);
    details.append(el('summary', title), body);
    // Dashboard sections are rebuilt with new samples, so remember what the user opened.
    const key = (parent.dataset.sectionKey || '') + '/' + title;
    body.dataset.sectionKey = key;
    details.open = this.openSections.get(key) ?? open;
    details.addEventListener('toggle', () => { if (details.isConnected) this.openSections.set(key, details.open); });
    parent.append(details);
    return body;
  }
  grid(parent) { const node = el('div', null, 'grid'); parent.append(node); return node; }

  async load() {
    if (this.loaded) return;
    this.loaded = true;
    this.panel.textContent = 'Loading…';
    try { this.applyDocument(await this.api('config')); }
    catch (error) {
      this.loaded = false;
      const retry = el('button', 'Retry');
      retry.addEventListener('click', () => this.load());
      this.panel.replaceChildren(el('p', error.message), retry);
      return;
    }
    this.build();
    this.applyConfiguration();
    if (this.document.recovery_notice) this.notice.textContent = this.document.recovery_notice;
    await this.poll();
    await Promise.all([this.perform(() => this.loadHistory()), this.perform(() => this.loadDevices())]);
  }
  applyDocument(document) {
    this.document = document;
    this.definition = document.definition;
    this.config = JSON.parse(JSON.stringify(document.profiles[document.selected]));
  }

  // Layout ---------------------------------------------------------------------------------

  build() {
    this.panel.replaceChildren();
    const row = el('div', null, 'help-navigation'), nav = el('nav', null, 'tabs');
    nav.setAttribute('role', 'tablist');
    nav.setAttribute('aria-label', this.definition.title + ' tools');
    this.tabs = {};
    this.views = {};
    for (const [name, label] of [['experiment', 'Connectivity experiments'], ['commands', 'Device commands']]) {
      const tab = el('button', label), view = el('div');
      tab.id = `${this.protocol}-${name}-tab`;
      view.id = `${this.protocol}-${name}-panel`;
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-controls', view.id);
      view.setAttribute('role', 'tabpanel');
      view.setAttribute('aria-labelledby', tab.id);
      tab.addEventListener('click', () => this.switchTab(name));
      tab.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === 'Home' ? 'experiment' : event.key === 'End' ? 'commands' : name === 'experiment' ? 'commands' : 'experiment';
        this.switchTab(next);
        this.tabs[next].focus();
      });
      this.tabs[name] = tab;
      this.views[name] = view;
      nav.append(tab);
    }
    row.append(nav, info(this.definition.title + ' tools', this.definition.introduction,
      'Connectivity experiments records repeated samples. Device commands runs one selected operation at a time.',
      'Changing tabs or protocols does not stop an experiment. Manual operations for a protocol are unavailable while its experiment is running.'));
    this.notice = el('p', null, 'protocol-notice');
    this.notice.setAttribute('role', 'status');
    this.panel.append(row, this.notice, this.views.experiment, this.views.commands);
    this.buildConfiguration();
    this.buildControls();
    this.dashboard = el('div');
    this.dashboard.dataset.sectionKey = 'dashboard';
    this.views.experiment.append(this.dashboard);
    this.buildHistory();
    this.buildEnvironment();
    this.buildCommands();
    this.switchTab(this.tab);
  }
  switchTab(name) {
    this.tab = name;
    for (const key of Object.keys(this.tabs)) {
      this.tabs[key].setAttribute('aria-selected', String(key === name));
      this.tabs[key].tabIndex = key === name ? 0 : -1;
      this.views[key].hidden = key !== name;
    }
    if (name === 'experiment') this.render(true);
    else if (!this.catalog) this.loadCatalog(false);
  }
  settingField(parent, key) {
    const spec = this.definition.settings[key];
    let node;
    if (spec.kind === 'choice') { node = el('select'); fill(node, spec.options); }
    else if (spec.kind === 'textarea') { node = el('textarea'); node.rows = 3; }
    else node = input({number: 'number', boolean: 'checkbox'}[spec.kind] || 'text');
    if (spec.kind === 'number') { node.min = spec.minimum; node.max = spec.maximum; node.step = spec.integer ? 1 : 'any'; }
    node.dataset.setting = key;
    parent.append(field(spec.label, node, spec.explanation));
    node.addEventListener('change', () => {
      if (spec.kind === 'number' && (node.value === '' || !node.checkValidity())) {
        this.notice.textContent = `${spec.label} must be ${spec.minimum}-${spec.maximum}${spec.integer ? ' (integer)' : ''}`;
        return;
      }
      this.config[key] = spec.kind === 'boolean' ? node.checked : spec.kind === 'number' ? Number(node.value) : node.value;
      this.scheduleSave();
      this.updateConfiguration();
    });
  }
  settings(parent, section) {
    const keys = Object.keys(this.definition.settings).filter(key => this.definition.settings[key].section === section);
    if (!keys.length) return;
    const grid = this.grid(parent);
    for (const key of keys) this.settingField(grid, key);
  }
  buildConfiguration() {
    const card = el('section'), details = el('details'), summary = el('summary', 'Experiment Configuration');
    details.className = 'protocol-configuration';
    details.open = true;
    this.summaryText = el('p', null, 'compact-summary');
    summary.append(this.summaryText);
    this.forms = el('div');
    details.append(summary, this.forms);
    card.append(details);
    this.views.experiment.append(card);

    const devices = this.section(this.forms, 'Device Selection', 'Each selected device has independent statistics. Identifiers are shown as reported, and no link between addresses is guessed.', true);
    this.settings(devices, 'devices');
    this.filter = input('search');
    this.filter.placeholder = 'Name, area, address, model…';
    this.filter.addEventListener('input', () => this.renderDevices());
    devices.append(field('Filter devices', this.filter, 'Selected devices always remain visible.'));
    this.deviceCount = el('p');
    this.deviceList = el('div', null, 'device-checklist');
    devices.append(this.deviceCount, this.deviceList);
    const deviceActions = el('div', null, 'actions');
    devices.append(deviceActions);
    this.button('Refresh devices and capabilities', this.protocol === 'bluetooth'
      ? 'Refresh devices. With the BlueZ source, this starts a local active scan for about six seconds.'
      : 'Refresh devices and the capabilities of selected devices. No device command is sent.', async () => {
      await this.flushSave(true);
      await this.loadDevices();
    }, deviceActions);

    const general = this.section(this.forms, 'General Settings', 'Set timing, limits, and server-side profiles. Each protocol has its own profiles. Auto Resume is off by default.', true);
    const profileGrid = this.grid(general);
    this.profileSelect = el('select');
    this.profileName = input('text');
    this.profileName.maxLength = 100;
    profileGrid.append(field('Saved profile', this.profileSelect, 'Choose a saved profile, then select Load Configuration.'),
      field('Profile name', this.profileName, 'Used to save, duplicate, or rename a profile.'));
    const actions = el('div', null, 'actions');
    general.append(actions);
    const change = (action, message, body) => async () => {
      await this.flushSave(action !== 'select' && action !== 'defaults' && action !== 'delete');
      this.applyDocument(await this.api('config', {action, ...body()}));
      this.applyConfiguration();
      this.notice.textContent = message;
    };
    const selected = () => ({name: this.document.selected});
    this.button('Load Configuration', 'Load the selected profile. This does not change devices.', change('select', 'Profile loaded', () => ({name: this.profileSelect.value})), actions);
    this.button('Save Configuration', 'Save the current settings with the profile name. Valid changes are also saved automatically.', change('save', 'Profile saved', () => ({name: this.profileName.value, config: this.config})), actions);
    this.button('Duplicate Profile', 'Copy the settings to a new profile name.', change('duplicate', 'Profile duplicated', () => ({name: this.profileName.value, config: this.config})), actions);
    this.button('Rename Profile', 'Rename the loaded profile.', change('rename', 'Profile renamed', () => ({...selected(), new_name: this.profileName.value})), actions);
    const remove = change('delete', 'Profile deleted', selected);
    this.button('Delete Profile', 'Delete the loaded profile. Recorded experiments are kept.', async () => {
      if (window.confirm(`Delete the profile "${this.document.selected}"?`)) await remove();
    }, actions);
    const restore = change('defaults', 'Default settings restored', selected);
    this.button('Restore Defaults', 'Replace every setting in the loaded profile, including the selected devices, with the defaults.', async () => {
      if (window.confirm(`Restore the default settings of "${this.document.selected}"?`)) await restore();
    }, actions);
    const file = input('file');
    file.accept = '.json,application/json';
    file.hidden = true;
    file.addEventListener('change', () => this.perform(async () => {
      const selectedFile = file.files[0];
      file.value = '';
      if (!selectedFile) return;
      if (selectedFile.size > 1000000) throw Error('The profile file is larger than 1 MB');
      const data = JSON.parse(await selectedFile.text());
      if (data.protocol && data.protocol !== this.protocol) throw Error('This profile is for another protocol: ' + data.protocol);
      this.applyDocument(await this.api('config', {action: 'import', name: data.name || this.profileName.value, config: data.config || data}));
      this.applyConfiguration();
      this.notice.textContent = 'Profile imported';
    }));
    general.append(file);
    this.button('Import Profile JSON', 'Import a profile exported from this protocol. The server validates it.', () => file.click(), actions);
    this.button('Export Profile JSON', 'Download the loaded profile. Measurements are not included.', () => {
      const data = JSON.stringify({schema_version: 1, protocol: this.protocol, name: this.document.selected, config: this.config}, null, 2);
      const url = URL.createObjectURL(new Blob([data], {type: 'application/json'})), link = el('a');
      link.href = url;
      link.download = this.protocol + '-profile.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, actions);
    this.settings(general, 'general');

    const acquisition = this.section(this.forms, 'Acquisition', 'Choose passive sources and active probes. The app sends probes only during an experiment or a manual operation.', true);
    this.settings(acquisition, 'acquisition');

    this.metricLists = {};
    for (const [group, title] of Object.entries(this.definition.groups)) {
      const body = this.section(this.forms, title, 'Select the metrics to calculate and display. Unavailable measurements remain N/A with an explanation.');
      const groupActions = el('div', null, 'actions'), list = el('div', null, 'metric-checklist');
      const keys = Object.keys(this.definition.metrics).filter(key => this.definition.metrics[key].group === group);
      this.metricButtons(groupActions, keys, 'Enable All', 'Disable All');
      body.append(groupActions);
      this.settings(body, group);
      for (const key of keys) {
        const metric = this.definition.metrics[key], checkbox = input('checkbox');
        checkbox.dataset.metric = key;
        checkbox.addEventListener('change', () => {
          const others = this.config.metrics.filter(item => item !== key);
          this.config.metrics = checkbox.checked ? [...others, key] : others;
          this.metricsChanged();
        });
        const wrapper = field(metric.label + (metric.unit ? ` (${metric.unit})` : ''), checkbox, metric.explanation), support = el('small');
        support.dataset.support = key;
        wrapper.append(support);
        list.append(wrapper);
      }
      body.append(list);
    }
    const conditions = this.section(this.forms, 'Experimental Conditions', 'Notes about the physical test. They are not automatic measurements. Changes during a run are saved with a timestamp.');
    const conditionGrid = this.grid(conditions);
    for (const [key, label, type] of this.definition.conditions) {
      const node = type === 'textarea' ? el('textarea') : input(type);
      if (type === 'number') node.step = 'any';
      node.dataset.condition = key;
      conditionGrid.append(field(label, node, 'Entered by the user and saved with the samples.'));
      node.addEventListener('change', () => {
        if (node.value === '') delete this.config.conditions[key];
        else this.config.conditions[key] = type === 'number' ? Number(node.value) : node.value;
        this.scheduleSave();
        if (this.running) this.scheduleConditions();
      });
    }
    this.settings(this.section(this.forms, 'Data Recording', 'Each protocol uses its own SQLite file in /data. Runs are kept until you delete them or enable retention.'), 'recording');
    this.settings(this.section(this.forms, 'Visualization Settings', 'Choose the dashboard components. Acquisition and recording are unchanged.'), 'visual');
    const all = el('div', null, 'actions');
    this.metricButtons(all, Object.keys(this.definition.metrics), 'Enable All Metrics', 'Disable All Metrics');
    this.forms.append(all);
  }
  metricButtons(parent, keys, enable, disable) {
    for (const enabled of [true, false]) this.button(enabled ? enable : disable, 'Change every metric checkbox in this group. Acquisition settings are unchanged.', () => {
      const others = this.config.metrics.filter(key => !keys.includes(key));
      this.config.metrics = enabled ? [...others, ...keys] : others;
      this.metricsChanged();
    }, parent);
  }
  metricsChanged() {
    for (const node of this.forms.querySelectorAll('[data-metric]')) node.checked = this.config.metrics.includes(node.dataset.metric);
    this.scheduleSave();
    this.updateConfiguration();
  }
  buildControls() {
    const card = el('section'), heading = el('h2', 'Experiment controls'), bar = el('div', null, 'actions');
    card.append(heading);
    this.views.experiment.append(card);
    help.heading(heading, ['Experiment controls', 'Only one experiment can run for each protocol. Different protocols can run at the same time, and the overlap is recorded. Matter reads from the Wi-Fi and Matter workspaces never overlap.']);
    card.append(bar);
    this.controls = {};
    for (const [operation, label, explanation] of [
      ['start', 'Start Experiment', 'Save the settings and start a new run.'],
      ['pause', 'Pause Experiment', 'Stop scheduling samples and pause the duration clock. A probe already in progress can finish.'],
      ['resume', 'Resume Experiment', 'Continue the run. Partial passive observations from the pause are discarded.'],
      ['stop', 'Stop Experiment', 'Stop the run. A request already delivered to a device can still finish.'],
      ['reset', 'Clear Live View', 'Clear the live view after the run. Recorded experiments remain in history.']]) {
      this.controls[operation] = this.button(label, explanation, async () => {
        if (operation === 'start') {
          await this.flushSave(true);
          await this.api('start', {config: this.config});
        } else await this.api(operation, {});
        await this.poll();
        await this.loadHistory();
        refreshStates();
      }, bar);
    }
    const marker = input('text');
    marker.maxLength = 4000;
    marker.placeholder = 'Device moved, obstacle added, interference started…';
    this.button('Add Event Marker', 'Add a timestamped note to the run, charts, and exports.', async () => {
      await this.api('event', {text: marker.value});
      marker.value = '';
      await this.poll();
    }, bar);
    const freeze = this.button('Pause visualization', 'Stop updating the dashboard. Acquisition and recording continue.', () => {
      this.frozen = !this.frozen;
      freeze.textContent = this.frozen ? 'Resume visualization' : 'Pause visualization';
      if (!this.frozen) this.render(true);
    }, bar);
    card.append(field('Event marker', marker, 'Describe what happened, then select Add Event Marker.'));
    this.liveState = el('p');
    this.liveState.setAttribute('role', 'status');
    card.append(this.liveState);
  }
  buildHistory() {
    const card = el('section'), heading = el('h2', 'Experiment history and export');
    card.append(heading);
    this.views.experiment.append(card);
    help.heading(heading, ['Experiment history and export', 'CSV contains one row per sample. JSON and ZIP also include settings, devices, capabilities, statistics, events, and metric definitions.', 'Exports can contain device addresses and network names. Review them before sharing.']);
    this.historySelect = el('select');
    card.append(field('Recorded experiment', this.historySelect, 'Choose a run to load, export, or delete.'));
    const actions = el('div', null, 'actions');
    card.append(actions);
    const chosen = () => { if (!this.historySelect.value) throw Error('Select an experiment'); return this.historySelect.value; };
    this.button('Refresh history', 'Reload the list of recorded runs.', () => this.loadHistory(), actions);
    this.button('Load experiment', 'Show the run in the dashboard. Charts show the latest 2000 samples, and exports contain every recorded sample.', async () => {
      await this.api('load', {id: chosen()});
      await this.poll();
    }, actions);
    this.button('Delete experiment', 'Permanently delete the run, its samples, and its events.', async () => {
      const id = chosen();
      if (!window.confirm('Delete this experiment and all its recorded measurements permanently?')) return;
      await this.api('delete', {id});
      await this.loadHistory();
      await this.poll();
    }, actions);
    for (const kind of ['csv', 'json', 'zip']) this.button('Export ' + kind.toUpperCase(), `Download the selected run as ${kind.toUpperCase()}.`, () => {
      location.href = `api/protocol/${this.protocol}/export?id=${encodeURIComponent(chosen())}&format=${kind}`;
    }, actions);
    this.storageText = el('p');
    card.append(this.storageText);
  }
  buildEnvironment() {
    const card = el('section'), heading = el('h2', 'Network and radio status'), actions = el('div', null, 'actions');
    card.append(heading);
    this.views.experiment.append(card);
    help.heading(heading, ['Network and radio status', 'Information from Home Assistant, its integrations, and local adapters. It describes the network or controller, not necessarily a selected device.', 'Refreshing does not start a topology or access point scan. Those scans are available in Device commands.']);
    card.append(actions);
    this.environment = el('div');
    this.environment.dataset.sectionKey = 'environment';
    this.overview = el('div');
    card.append(this.environment, this.overview);
    this.button('Refresh status', 'Read the current network and scanner information.', async () => {
      this.renderEnvironment(await this.api('environment'));
    }, actions);
    this.button('Show 2.4 GHz channels', 'Compare the known BLE, Thread, Zigbee, and Wi-Fi channels. This does not scan or measure interference.', async () => {
      this.renderOverview(await request('all/overview'));
    }, actions);
  }

  // Configuration --------------------------------------------------------------------------

  applyConfiguration() {
    for (const node of this.forms.querySelectorAll('[data-setting]')) {
      const value = this.config[node.dataset.setting];
      if (node.type === 'checkbox') node.checked = value === true; else node.value = value ?? '';
    }
    for (const node of this.forms.querySelectorAll('[data-condition]')) node.value = this.config.conditions[node.dataset.condition] ?? '';
    for (const node of this.forms.querySelectorAll('[data-metric]')) node.checked = this.config.metrics.includes(node.dataset.metric);
    fill(this.profileSelect, Object.keys(this.document.profiles).map(name => [name, name]));
    this.profileSelect.value = this.document.selected;
    this.profileName.value = this.document.selected;
    this.renderDevices();
    this.updateConfiguration();
  }
  updateConfiguration() {
    const config = this.config;
    const groups = [...new Set(config.metrics.map(key => this.definition.metrics[key]?.group))].map(group => this.definition.groups[group]).filter(Boolean);
    const names = config.device_ids.map(id => this.devices.find(device => device.id === id)?.name || id);
    this.summaryText.textContent = [groups.join(', ') || 'No metrics selected', names.join(', ') || 'No device selected',
      config.interval + ' s requested', this.status?.run?.state || 'Idle'].join(' | ');
    const automatic = config.termination === 'automatic';
    for (const [key, visible] of [['limit_kind', automatic], ['duration_minutes', automatic && config.limit_kind === 'time'],
      ['count', automatic && config.limit_kind === 'samples'], ['concurrency', config.allow_concurrent]]) {
      this.forms.querySelector(`[data-setting="${key}"]`).closest('.help-field').hidden = !visible;
    }
    for (const node of this.forms.querySelectorAll('input,select,textarea,button:not(.info-button)')) {
      node.disabled = this.running && !node.dataset.condition && node !== this.filter;
    }
    for (const node of this.forms.querySelectorAll('[data-support]')) {
      const unavailable = this.definition.metrics[node.dataset.support].unavailable;
      const states = config.device_ids.map(id => [this.devices.find(device => device.id === id)?.name || id, this.capabilities[id]?.[node.dataset.support]]);
      node.textContent = unavailable ? unavailable[0].replaceAll('_', ' ') : states.length
        ? states.map(([name, item]) => `${name}: ${item?.status.replaceAll('_', ' ') || 'refresh devices to check'}`).join(' | ')
        : 'Select a device to check support';
      node.title = states.map(([name, item]) => item ? `${name}: ${item.reason}` : '').filter(Boolean).join('\n');
    }
  }
  scheduleSave() {
    clearTimeout(this.saveTimer);
    this.notice.textContent = 'Unsaved configuration changes';
    this.saveTimer = setTimeout(() => this.perform(() => this.save()), 400);
  }
  save() {
    clearTimeout(this.saveTimer);
    this.saveTimer = null;
    const name = this.document.selected, config = JSON.parse(JSON.stringify(this.config));
    const saving = this.saveChain.catch(() => {}).then(() => this.api('config', {action: 'save', name, config}));
    this.saveChain = saving.catch(() => {});
    return saving.then(() => { if (!this.saveTimer) this.notice.textContent = 'Configuration saved on the server'; });
  }
  /* Finish pending automatic saves before another profile operation. */
  async flushSave(keepChanges) {
    if (this.saveTimer && keepChanges) return this.save();
    clearTimeout(this.saveTimer);
    this.saveTimer = null;
    await this.saveChain;
  }
  scheduleConditions() {
    clearTimeout(this.conditionTimer);
    this.conditionTimer = setTimeout(() => this.perform(async () => {
      await this.api('conditions', {conditions: this.config.conditions});
      await this.poll();
    }), 400);
  }
  async loadDevices() {
    this.deviceCount.textContent = 'Loading devices…';
    try {
      const data = await this.api('devices');
      this.devices = data.devices;
      this.capabilities = data.capabilities;
    } catch (error) {
      this.deviceCount.textContent = 'Devices could not be loaded.';
      throw error;
    }
    this.renderDevices();
    this.updateConfiguration();
    this.renderCommandDevices();
  }
  renderDevices() {
    const words = this.filter.value.toLowerCase().split(/\s+/).filter(Boolean), selected = new Set(this.config.device_ids);
    const known = new Set(this.devices.map(device => device.id));
    const missing = [...selected].filter(id => !known.has(id)).map(id => ({id, name: id, summary: 'Not found in the current device list'}));
    const matches = this.devices.filter(device => {
      const text = [device.name, device.area, device.manufacturer, device.model, device.summary].join(' ').toLowerCase();
      return selected.has(device.id) || words.every(word => text.includes(word));
    });
    const ordered = [...missing, ...matches.filter(device => selected.has(device.id)), ...matches.filter(device => !selected.has(device.id))];
    const shown = ordered.slice(0, Math.max(60, selected.size));
    this.deviceCount.textContent = `${this.devices.length} devices found | ${selected.size} selected` +
      (shown.length < ordered.length ? ` | Showing ${shown.length} of ${ordered.length}. Use the filter to find more.` : '');
    this.deviceList.replaceChildren(...shown.map(device => {
      const checkbox = input('checkbox');
      checkbox.checked = selected.has(device.id);
      checkbox.disabled = this.running;
      checkbox.addEventListener('change', () => {
        const others = this.config.device_ids.filter(id => id !== device.id);
        this.config.device_ids = checkbox.checked ? [...others, device.id] : others;
        this.scheduleSave();
        this.updateConfiguration();
      });
      const wrapper = field(device.name + (device.area ? ' | ' + device.area : ''), checkbox,
        `Identifier: ${device.id}`, `Manufacturer: ${device.manufacturer || 'N/A'}. Model: ${device.model || 'N/A'}.`);
      wrapper.append(el('small', device.summary));
      return wrapper;
    }));
  }
  async loadHistory() {
    this.history = await this.api('history');
    fill(this.historySelect, this.history.map(run => [run.id, `${run.name} | ${localTime(run.started_at)} | ${run.state} | ${run.devices.map(device => device.name).join(', ')}`]));
  }

  // Dashboard ------------------------------------------------------------------------------

  async poll() {
    if (this.polling || !this.status && !this.dashboard) return;
    this.polling = true;
    try {
      const wasRunning = this.running;
      this.status = await this.api('status');
      const run = this.status.run, running = this.running;
      this.liveState.textContent = run ? [run.state, Number(run.elapsed_s).toFixed(1) + ' s', run.acquired_samples + ' samples',
        run.infrastructure_failures ? run.infrastructure_failures + ' samples excluded (infrastructure unavailable)' : null,
        run.error, run.end_reason, this.frozen ? 'Visualization paused; acquisition continues' : null].filter(Boolean).join(' | ')
        : 'Idle | No experiment started';
      this.controls.start.disabled = running;
      this.controls.pause.disabled = !running || run.state !== 'Running';
      this.controls.resume.disabled = run?.state !== 'Paused';
      this.controls.stop.disabled = !running;
      this.controls.reset.disabled = running || !run;
      this.storageText.textContent = `SQLite: ${(this.status.storage.database_bytes / 1048576).toFixed(2)} MiB | ${this.status.storage.recorded_samples} recorded samples`;
      if (wasRunning !== running) {
        this.renderDevices();
        this.perform(() => this.loadHistory());
      }
      this.updateConfiguration();
      this.commandControls();
      this.render();
    } catch (error) { this.notice.textContent = error.message; }
    finally { this.polling = false; }
  }
  destroyCharts() {
    for (const dispose of this.disposers) dispose();
    this.disposers = [];
  }
  render(force = false) {
    if (!this.dashboard || !this.status || !this.visible || this.tab !== 'experiment' || this.frozen || charts.interacting) return;
    const run = this.status.run, config = run?.configuration;
    const key = JSON.stringify([run?.id, run?.state, run?.acquired_samples, this.status.events.length, this.status.events.at(-1)?.timestamp]);
    if (!force && key === this.renderKey) return;
    this.renderKey = key;
    const canvases = [...this.dashboard.querySelectorAll('canvas')], focused = canvases.indexOf(document.activeElement);
    // Keep the page height while rebuilding, so the scroll position does not move.
    this.dashboard.style.minHeight = this.dashboard.offsetHeight + 'px';
    this.destroyCharts();
    this.dashboard.replaceChildren();
    if (!run) this.dashboard.append(el('p', 'No experiment loaded. Select devices and start an experiment.'));
    else this.renderRun(run, config);
    this.dashboard.style.minHeight = '';
    if (focused >= 0) this.dashboard.querySelectorAll('canvas')[focused]?.focus({preventScroll: true});
  }
  renderRun(run, config) {
    const {samples, statistics, events} = this.status, metrics = this.definition.metrics;
    const devices = run.devices, enabled = config.metrics.filter(key => metrics[key]);
    const overview = this.section(this.dashboard, 'Experiment Overview', 'Cumulative statistics use every non-warm-up sample. Charts use up to 2000 recent samples across devices.', true);
    overview.append(el('p', `${run.name} | ${run.state} | ${run.acquired_samples} samples` +
      (run.concurrent_protocols?.length ? ` | Other experiments at start: ${run.concurrent_protocols.join(', ')}` : '')));
    if (run.description) overview.append(el('p', run.description));
    if (run.infrastructure_failures) overview.append(el('p', `${run.infrastructure_failures} samples could not be taken because a local service or adapter was unavailable. They are not counted as device failures.`, 'protocol-notice'));

    for (const [group, title] of Object.entries(this.definition.groups)) {
      const keys = enabled.filter(key => metrics[key].group === group);
      if (!keys.length) continue;
      const body = this.section(this.dashboard, title, 'Cumulative values use the full run. Rolling values use the configured number of recent samples. Per-link values show the latest report.', true);
      if (config.show_cards) body.append(this.metricTable(run, keys, config));
      if (config.show_charts) for (const key of keys) this.chart(body, key, samples, devices, config, events);
    }
    const timed = samples.some(row => row.source === 'remote_read' && row.ok && !row.warmup);
    for (const [show, title, options] of [
      [config.show_histogram && timed, 'Probe duration histogram', {kind: 'latency', cdf: false}],
      [config.show_cdf && timed, 'Probe duration cumulative distribution', {kind: 'latency', cdf: true}],
      [config.show_rssi_distribution && enabled.includes('last_rssi'), 'RSSI distribution', {kind: 'rssi', cdf: false}]]) {
      if (!show) continue;
      const body = this.section(this.dashboard, title, 'Uses valid, non-warm-up samples in the live buffer. It describes observed samples, not every radio frame.');
      this.whenOpen(body, () => charts.distribution(body, {...options, rows: samples, devices}));
    }
    if (config.show_timeline && samples.some(row => row.source === 'remote_read')) {
      const body = this.section(this.dashboard, 'Probe outcome timeline', 'Includes active probes only. An outage begins when the configured number of consecutive failures is reached.', true);
      charts.timeline(body, samples, devices, config.failure_threshold);
    }
    if (config.show_links) {
      const rows = devices.flatMap(device => Object.entries(statistics[device.id]?.cumulative.links || {}).map(([name, link]) =>
        [device.name, name, link.observations, link.mean_rssi, link.minimum_rssi, link.maximum_rssi, link.rssi_std]));
      if (rows.length) {
        const body = this.section(this.dashboard, 'Reported links', 'RSSI statistics for each reported link. Links from different sources may describe different measurements.', true);
        body.append(table(['Device', 'Link or source', 'RSSI observations', 'Mean (dBm)', 'Minimum (dBm)', 'Maximum (dBm)', 'Standard deviation (dB)'], rows));
      }
    }
    const log = this.section(this.dashboard, 'Experimental Events', 'Saved with the experiment: state changes, notes, conditions, overlapping experiments, and infrastructure failures.');
    for (const event of events.slice().reverse()) {
      log.append(el('p', [localTime(event.timestamp), event.kind, event.text, Object.keys(event.data || {}).length ? JSON.stringify(event.data) : null].filter(Boolean).join(' | ')));
    }
    const diagnostics = this.section(this.dashboard, 'Device Diagnostics', 'Latest raw response, measurement sources, and capabilities for each device.');
    for (const device of devices) {
      const body = this.section(diagnostics, device.name, 'Values in the original format, without derived identifiers.');
      const latest = this.status.latest[device.id];
      this.whenOpen(body, () => body.append(el('pre', JSON.stringify({device, latest_error: latest?.error, latest_raw: latest?.raw,
        latest_measurements: latest?.measurements || [], capabilities: run.capabilities[device.id]}, null, 2))));
    }
  }
  /* Hidden sections have no width and can be expensive, so build their content when opened. */
  whenOpen(body, build) {
    const details = body.parentElement;
    let done = false;
    const run = () => { if (details.open && !done) { done = true; build(); } };
    details.addEventListener('toggle', run);
    run();
  }
  metricTable(run, keys, config) {
    return table(['Metric', ...run.devices.map(device => device.name)], keys.map(key => {
      const metric = this.definition.metrics[key], label = el('th', metric.label);
      label.scope = 'row';
      label.append(info(metric.label, metric.explanation));
      return [label, ...run.devices.map(device => {
        const capability = run.capabilities[device.id]?.[key], statistics = this.status.statistics[device.id];
        const value = statistics?.cumulative[key], cell = el('td');
        if (capability?.status !== 'supported' && (value === null || value === undefined)) {
          cell.append('N/A', el('small', capability?.reason || 'Unavailable'));
          return cell;
        }
        if (metric.link && Array.isArray(value)) {
          for (const item of value) cell.append(el('div', `${item.link}: ${format(item.value, metric.unit)}`));
        } else cell.append(format(value, metric.unit));
        const rolling = statistics?.rolling[key];
        if (config.show_rolling && typeof rolling === 'number') cell.append(el('small', 'Rolling: ' + format(rolling, metric.unit)));
        return cell;
      })];
    }));
  }
  chart(parent, key, rows, devices, config, events) {
    const metric = this.definition.metrics[key];
    const builtIn = ['read_duration', 'actual_interval', 'scheduling_delay', 'success_rate'].includes(key);
    const hasData = builtIn ? rows.some(row => key !== 'read_duration' && key !== 'success_rate' || row.source === 'remote_read')
      : metric.link ? rows.some(row => row.neighbors.some(link => Number.isFinite(link[metric.link])))
      : metric.plot && rows.some(row => Number.isFinite(row.values[key]));
    if (!hasData) return;
    const heading = el('h3', metric.label);
    parent.append(heading);
    help.heading(heading, [metric.label, metric.explanation, 'Hover or tap for exact values. Use the wheel to zoom and drag to pan. Gaps show missing values.']);
    const draw = () => charts.series(parent, {
      key, rows, devices, unit: metric.unit, window: config.chart_window, view: this.view, events,
      rolling: config.show_rolling, rollingWindow: config.rolling_window, disposers: this.disposers,
      ...(metric.link ? {link: metric.link} : builtIn ? {} : {value: row => row.values[key] ?? null})});
    draw();
  }

  // Network status -------------------------------------------------------------------------

  renderEnvironment(sections) {
    this.environment.replaceChildren();
    for (const item of sections) {
      const body = this.section(this.environment, item.title, item.reason || 'Current information from this source.', true);
      body.append(el('p', [item.status.replaceAll('_', ' '), item.reason].filter(Boolean).join(' | ')));
      if (item.facts?.length) body.append(table(['Property', 'Value'], item.facts));
      if (item.edges?.length) body.append(networkMap(item.edges));
      if (item.rows?.length) body.append(table(item.columns, item.rows));
    }
  }
  renderOverview(data) {
    this.overview.replaceChildren(el('h3', 'Known 2.4 GHz channels'), el('p', data.note), spectrum(data.bands),
      table(['Network', 'Technology', 'Channel', 'Center (MHz)', 'Range (MHz)'],
        data.bands.map(band => [band.label, band.technology, band.channel, band.center_mhz, `${band.low_mhz}-${band.high_mhz}`])),
      el('h3', 'Nominal overlap'));
    this.overview.append(data.overlaps.length
      ? table(['First', 'Second', 'Overlap (MHz)'], data.overlaps.map(item => [item.first, item.second, item.overlap_mhz]))
      : el('p', 'No overlap was found between the known channels.'));
  }

  // Manual operations ----------------------------------------------------------------------

  buildCommands() {
    const view = this.views.commands, target = el('section'), heading = el('h2', 'Device commands');
    view.append(target);
    target.append(heading);
    help.heading(heading, ['Device commands', 'Run one operation at a time. Opening this tab does not run an operation. Failed operations are not repeated automatically.', 'Review the device, values, and displayed impact before sending.']);
    target.append(el('p', 'Operations run only when you select “Run operation”.'));
    this.commandDevice = el('select');
    this.commandDevice.addEventListener('change', () => this.loadCatalog(false));
    target.append(field('Device', this.commandDevice, 'This selection is separate from the experiment devices.'));
    const actions = el('div', null, 'actions');
    target.append(actions);
    this.reloadButton = this.button('Refresh operations', 'Reload the available operations.', async () => {
      await this.loadDevices();
      await this.loadCatalog(false);
    }, actions);
    if (this.protocol === 'bluetooth') this.liveButton = this.button('Query device', 'Connect to the device, list its GATT services, and disconnect. This creates Bluetooth traffic.', () => this.loadCatalog(true), actions);
    this.catalogStatus = el('p');
    this.catalogStatus.setAttribute('role', 'status');
    this.operationSelect = el('select');
    this.operationSelect.addEventListener('change', () => this.renderOperation());
    this.operationText = el('p');
    this.operationImpact = el('p', null, 'help-text');
    target.append(this.catalogStatus, field('Operation', this.operationSelect, 'Choose an operation available for this device or network.'), this.operationText, this.operationImpact);

    const parameters = el('section'), title = el('h2', 'Parameters');
    view.append(parameters);
    parameters.append(title);
    help.heading(title, ['Parameters', 'The app checks these values before sending. The device can apply additional limits.']);
    this.operationFields = this.grid(parameters);
    this.operationTimeout = input('number');
    Object.assign(this.operationTimeout, {min: 1, max: 120, step: 'any', value: 15});
    const timeoutGrid = this.grid(parameters);
    timeoutGrid.append(field('Timeout (s)', this.operationTimeout, 'Local wait for the operation. Network map scans and notification listening use their own duration. A timeout does not prove that the operation did not run.'));
    const send = el('div', null, 'actions');
    parameters.append(send);
    this.operationMessage = el('p', null, 'protocol-notice');
    this.operationMessage.setAttribute('role', 'status');
    this.requestPreview = el('pre');
    this.requestPreview.hidden = true;
    this.previewButton = this.button('Preview request', 'Show the request without sending it.', () => {
      try { this.showRequest(this.operationRequest()); } catch (error) { this.operationMessage.textContent = error.message; }
    }, send);
    this.sendButton = this.button('Run operation', 'Send the selected operation once.', () => this.sendOperation(), send);
    this.sendButton.classList.add('primary-action');
    parameters.append(this.operationMessage, this.requestPreview);

    const result = el('section'), resultTitle = el('h2', 'Operation result'), history = el('details');
    view.append(result);
    result.append(resultTitle);
    help.heading(resultTitle, ['Operation result', 'Shows the latest response or error. Check the device when the physical result is important.', 'Page history contains up to 20 successful results and is cleared when the page reloads.']);
    this.resultMeta = el('p');
    this.result = el('pre', 'No operations have been run on this page.');
    this.resultHistory = el('div');
    history.append(el('summary', 'Page history'), this.resultHistory);
    result.append(this.resultMeta, this.result, history);
    this.renderCommandDevices();
    this.renderOperation();
  }
  renderCommandDevices() {
    if (!this.commandDevice) return;
    const previous = this.commandDevice.value;
    fill(this.commandDevice, [['', this.protocol === 'bluetooth' ? 'Select a device…' : 'Network operations'],
      ...this.devices.map(device => [device.id, [device.name, device.area, device.summary].filter(Boolean).join(' | ')])]);
    if (previous !== this.commandDevice.value && this.tab === 'commands') this.loadCatalog(false);
  }
  async loadCatalog(live) {
    const revision = ++this.catalogRequest, id = this.commandDevice.value;
    this.catalog = {operations: []};
    this.renderOperations();
    this.catalogStatus.textContent = live ? 'Connecting to the device…' : 'Loading operations…';
    try {
      const catalog = await this.api(`catalog?id=${encodeURIComponent(id)}${live ? '&live=1' : ''}`);
      if (revision !== this.catalogRequest) return;
      this.catalog = catalog;
      this.catalogStatus.textContent = [catalog.note, 'Source: ' + catalog.source].filter(Boolean).join(' | ');
      this.renderOperations();
    } catch (error) {
      if (revision === this.catalogRequest) this.catalogStatus.textContent = error.message;
    }
  }
  get operation() { return this.catalog?.operations.find(item => item.id === this.operationSelect.value); }
  renderOperations() {
    fill(this.operationSelect, this.catalog.operations.map(item => [item.id, item.name]));
    this.renderOperation();
  }
  renderOperation() {
    const operation = this.operation;
    this.operationText.textContent = operation?.description || 'No operation is available for this selection.';
    this.operationImpact.textContent = operation?.impact || '';
    this.operationImpact.hidden = !operation?.impact;
    this.operationMessage.textContent = '';
    this.requestPreview.hidden = true;
    this.operationFields.replaceChildren();
    const nodes = {};
    for (const item of operation?.fields || []) {
      let node;
      if (item.kind === 'choice') node = el('select');
      else if (item.kind === 'json') { node = el('textarea'); node.rows = 5; node.spellcheck = false; }
      else node = input({number: 'number', boolean: 'checkbox'}[item.kind] || 'text');
      if (item.kind === 'number') { node.min = item.minimum; node.max = item.maximum; node.step = item.integer ? 1 : 'any'; }
      if (item.placeholder) node.placeholder = item.placeholder;
      node.dataset.parameter = item.name;
      nodes[item.name] = node;
      if (item.kind === 'choice') {
        const update = () => {
          const parent = item.depends_on ? nodes[item.depends_on].value : null;
          const options = item.options.filter(option => option.length < 3 || option[2] === parent);
          fill(node, options.length ? options : [['', 'No known values']]);
        };
        update();
        if (item.depends_on) nodes[item.depends_on].addEventListener('change', update);
      }
      if (item.default !== undefined) { if (item.kind === 'boolean') node.checked = item.default; else node.value = item.default; }
      this.operationFields.append(field(item.label, node, item.help || (item.required ? 'Required.' : 'Optional.'),
        ...(item.kind === 'number' ? [`Allowed values: ${item.minimum}-${item.maximum}.`] : [])));
    }
    if (operation && !operation.fields.length) this.operationFields.append(el('p', 'This operation has no parameters.'));
    this.commandControls();
  }
  commandControls() {
    if (!this.sendButton) return;
    const blocked = this.sending || this.running;
    this.sendButton.disabled = blocked || !this.operation;
    this.previewButton.disabled = this.sending || !this.operation;
    this.reloadButton.disabled = this.sending;
    this.commandDevice.disabled = this.operationSelect.disabled = this.sending;
    if (this.liveButton) this.liveButton.disabled = blocked || !this.commandDevice.value;
    this.sendButton.title = this.running ? 'Stop the experiment before running an operation.' : '';
  }
  operationRequest() {
    if (!this.operation) throw Error('Select an operation');
    const parameters = {};
    for (const item of this.operation.fields) {
      const node = this.operationFields.querySelector(`[data-parameter="${item.name}"]`);
      if (item.kind === 'boolean') { parameters[item.name] = node.checked; continue; }
      if (node.value === '') {
        if (item.required) throw Error(`Enter ${item.label}.`);
        continue;
      }
      if (item.kind === 'number') {
        if (!node.checkValidity()) throw Error(`${item.label} must be ${item.minimum}-${item.maximum}.`);
        parameters[item.name] = Number(node.value);
      } else if (item.kind === 'json') {
        try { parameters[item.name] = JSON.parse(node.value); } catch { throw Error(`${item.label}: enter valid JSON.`); }
      } else parameters[item.name] = node.value;
    }
    return {id: this.commandDevice.value, operation: this.operation.id, parameters, timeout: Number(this.operationTimeout.value)};
  }
  showRequest(body) {
    this.operationMessage.textContent = '';
    this.requestPreview.textContent = JSON.stringify(body, null, 2);
    this.requestPreview.hidden = false;
  }
  async sendOperation() {
    let body;
    try { body = this.operationRequest(); } catch (error) { this.operationMessage.textContent = error.message; return; }
    const name = this.operation.name;
    this.showRequest(body);
    this.sending = true;
    this.commandControls();
    this.operationMessage.textContent = 'Running operation…';
    try {
      const response = await this.api('execute', body), text = JSON.stringify(response.result, null, 2);
      this.resultMeta.textContent = `${name} | ${localTime(response.timestamp)} | ${response.elapsed_ms} ms`;
      this.result.textContent = text;
      this.operationMessage.textContent = 'Operation completed.';
      const item = el('details');
      item.append(el('summary', this.resultMeta.textContent), el('pre', text));
      this.resultHistory.prepend(item);
      while (this.resultHistory.children.length > 20) this.resultHistory.lastElementChild.remove();
    } catch (error) {
      this.resultMeta.textContent = name + ' | result not confirmed';
      this.result.textContent = error.message + '\nNo automatic retry was made.';
      this.operationMessage.textContent = error.message;
    } finally {
      this.sending = false;
      this.commandControls();
    }
  }
}

// Protocol selector ---------------------------------------------------------------------------

const main = document.querySelector('main'), matterPanel = el('div'), workspaces = {}, protocolTabs = {}, panels = {matter: matterPanel};
const matterNavigation = document.getElementById('experimentTab').closest('.help-navigation') || document.getElementById('experimentTab').closest('nav');
const selectorRow = el('div', null, 'help-navigation protocol-selector'), selector = el('nav', null, 'protocol-tabs');
selector.setAttribute('role', 'tablist');
selector.setAttribute('aria-label', 'Protocol');
selectorRow.append(selector, info('Protocol', 'Choose the technology to test. Each protocol has its own experiments, commands, profiles, and history.',
  'Changing protocols does not stop an experiment. A dot marks every protocol with an active experiment.',
  'Experiments for different protocols can run at the same time. Bluetooth, Thread, Zigbee, and many Wi-Fi networks share the 2.4 GHz band, so simultaneous tests can affect each other.'));
matterNavigation.before(selectorRow);
selectorRow.after(matterPanel);
// Moving the existing elements keeps their event handlers and state.
matterPanel.append(matterNavigation, document.getElementById('overviewPanel'), document.getElementById('networkMapPanel'), document.getElementById('batteryPanel'), document.getElementById('experimentPanel'), document.getElementById('commandsPanel'), document.getElementById('commissioningPanel'));

let current = null;
function remember(name) { try { localStorage.setItem('connectivity-protocol', name); } catch { /* Storage can be blocked. */ } }
function remembered() { try { return localStorage.getItem('connectivity-protocol'); } catch { return null; } }

function selectProtocol(name, focus = false) {
  current = name;
  remember(name);
  for (const [id] of PROTOCOLS) {
    const selected = id === name;
    protocolTabs[id].setAttribute('aria-selected', String(selected));
    protocolTabs[id].tabIndex = selected ? 0 : -1;
    panels[id].hidden = !selected;
    if (workspaces[id]) workspaces[id].visible = selected;
  }
  if (focus) protocolTabs[name].focus();
  const workspace = workspaces[name];
  if (!workspace) { window.dispatchEvent(new Event('resize')); return; } // Matter charts need their visible width.
  if (workspace.loaded) { workspace.render(true); workspace.poll(); } else workspace.load();
}
for (const [index, [name, label]] of PROTOCOLS.entries()) {
  const tab = el('button', label);
  tab.type = 'button';
  tab.id = 'protocol-tab-' + name;
  tab.setAttribute('role', 'tab');
  if (name !== 'matter') {
    panels[name] = el('div', null, 'protocol-workspace');
    main.append(panels[name]);
    workspaces[name] = new Workspace(name, panels[name]);
  }
  panels[name].id = 'protocol-panel-' + name;
  panels[name].setAttribute('role', 'tabpanel');
  panels[name].setAttribute('aria-labelledby', tab.id);
  tab.setAttribute('aria-controls', panels[name].id);
  tab.addEventListener('click', () => selectProtocol(name));
  tab.addEventListener('keydown', event => {
    const last = PROTOCOLS.length - 1;
    const next = {ArrowLeft: index ? index - 1 : last, ArrowRight: index < last ? index + 1 : 0, Home: 0, End: last}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    selectProtocol(PROTOCOLS[next][0], true);
  });
  protocolTabs[name] = tab;
  selector.append(tab);
}
async function refreshStates() {
  try {
    const states = await request('all/states');
    for (const [name, label] of PROTOCOLS) {
      const active = ACTIVE_STATES.includes(states[name]);
      protocolTabs[name].classList.toggle('active-experiment', active);
      protocolTabs[name].setAttribute('aria-label', active ? `${label}, experiment ${states[name].toLowerCase()}` : label);
    }
  } catch { /* The selected workspace reports connection errors. */ }
}
const saved = remembered();
selectProtocol(PROTOCOLS.some(([name]) => name === saved) ? saved : 'matter');
refreshStates();
setInterval(() => {
  const workspace = workspaces[current];
  if (!document.hidden && workspace?.dashboard) workspace.poll();
}, 1000);
setInterval(() => { if (!document.hidden) refreshStates(); }, 5000);
})();
