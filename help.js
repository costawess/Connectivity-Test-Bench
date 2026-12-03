/* Contextual English help shared by static UI and SDK-generated fields. */
(()=>{
 const entries={
  app:['Connectivity Test Bench','Use this app to compare Matter/Thread, Bluetooth/BLE, Zigbee, and Wi-Fi connectivity under different distances, environments, and sampling settings. HNL is the app identity.','The experiment tab collects repeated reads and measurements. The device commands tab sends one selected command at a time.'],
  navigation:['Tools and tabs','Connectivity & data access answers two questions for one device: how connectivity changes with distance, and how its data can be accessed. Network map shows reported Thread neighbor links, observed Matter reports and events, and connectivity alerts, with hover details. Battery shows the battery level over time, drain rate, and estimated remaining time for every battery-powered device. Connectivity experiments has every setting and the detailed dashboard. Device commands lets you inspect supported commands, choose parameters, and send an individual request. Commissioning adds devices with their Matter setup code, several in a row if you like, and removes devices.','Switching tabs does not stop a running experiment. Manual commands and active command discovery are unavailable until the experiment stops.'],
  configuration:['Experiment configuration','Choose the device and how the run should stop, then set the sampling interval and response timeout. Distance and environment are notes saved with the measurements.','The default is a five-minute run. Sleep management is a separate setting that controls whether active-window requests are made during the run.'],
  device:['Device','Select the physical Matter device to evaluate. The label includes its Home Assistant name and area when available, Matter node ID, and serial or unique ID.','Use the identification panel to distinguish devices of the same model. This selector controls the experiment; the command tab has its own device selector.'],
  limitKind:['Stop condition','Run duration stops the experiment after the selected number of minutes. Number of reads stops after the chosen number of completed attempts, including failed attempts.','In duration mode, slow reads reduce the number of completed samples. The time limit also ends the local wait for an unfinished read; that canceled attempt is not recorded as a radio failure.'],
  durationMinutes:['Duration in minutes','How long the experiment runs. The default is 5 minutes; allowed values are 0.01 to 1440 minutes. Fractional minutes are supported: 0.5 means 30 seconds.','This is the experiment limit, separate from the requested active window in Sleep management. The time-axis graphs show when reads actually occurred.'],
  count:['Number of reads','The number of completed read attempts before the experiment stops, from 1 to 10000. Both successful reads and failed attempts count.','This does not guarantee a fixed duration: timeouts and slow reads can lengthen the run. Graphs use the read sequence on the X axis in this mode.'],
  distance:['Distance','Enter the distance in meters between the device and the reference point used in your experiment, such as a border router. Use the same reference point when comparing runs.','This is a recorded annotation, not an automatic distance measurement. Changing it does not move a device or change its radio settings.'],
  environment:['Environment','Describe the test conditions, for example "Line of sight", "One brick wall", or "Upstairs". This text is saved with each sample and exported in the CSV.','This is a note for comparing runs; it does not change Home Assistant or the device configuration.'],
  interval:['Interval between reads','The target spacing between read starts, in seconds. Allowed range: 0.5 to 3600 seconds. A value of 1 requests roughly one read per second when reads finish quickly enough.','Reads are sequential. If one read takes longer than the interval, the next starts after it finishes; reads do not overlap. Short intervals create more traffic and may increase battery use.'],
  timeout:['Read timeout','The maximum local wait for an individual read response, in seconds, from 2 to 120. A timeout produces a failed attempt unless the overall experiment deadline cancels the local wait first.','A timeout can come from sleep, network conditions, or server issues; it is not proof of radio packet loss. A controller operation may still finish after the app stops waiting.'],
  identification:['Selected device identification','Check these details before starting, especially when several sensors share the same model name. Name and area come from Home Assistant; most other fields come from cached Matter information.','A missing value means it was not supplied by the device or HA. The link opens the matched device page in HA, when a match is available.'],
  refresh:['Refresh devices','Reload the cached Matter node list and Home Assistant names and areas. Use this after adding or renaming devices.','This does not start an experiment or actively query every sensor. It preserves the selection if the selected device is still listed.'],
  start:['Start experiment','Start a new run for the selected device using the settings above and the sleep-management settings below. New samples are saved in SQLite and appear in the graphs.','Starting creates a new run; previous runs remain available for CSV export. Start is unavailable in Idle mode, during another experiment, or while a manual command is in progress.'],
  stop:['Stop experiment','Stop new local reads and active-window renewals, and cancel the app wait for an in-progress operation. Completed samples remain saved.','A request already received by the Matter controller may still finish remotely. Stopping does not revoke an active window that the device has already granted.'],
  progress:['Run progress','Shows the current run limit, start time, and whether it is running or why it ended. Time and read-count limits are separate ways to end a run.','The live summary shows elapsed time and, for duration-limited runs, estimated time remaining.'],
  messages:['Experiment messages','Validation and connection messages appear here, for example when settings are outside allowed ranges or the Matter Server cannot be reached.','Correct the displayed problem before starting another run. A message about a timeout or API failure does not identify a radio fault by itself.'],
  sessions:['Saved runs for export','Each item is a saved experiment identified by date, time, device, and completed reads. Earlier versions showed an internal hexadecimal run ID instead.','This selection controls CSV downloads. It does not load an older run into the graphs, which show the current run.'],
  export:['Results CSV','Download the run selected in Saved runs for export. The CSV includes timestamps, device identity, experiment settings, outcomes, durations, and neighbor measurements.','There is one row per neighbor per read. Deduplicate by session and sequence before calculating read success rates; multiple neighbors do not represent multiple read attempts.'],
  sleepExport:['Sleep events CSV','Download active-window request events for the run selected in Saved runs for export. It records request times, requested and promised durations, responses, and errors.','A run with no active-window requests can produce a file with only column headings. Use the results CSV for read and neighbor measurements.'],
  sleep:['Sleep management','Configure how the experiment handles a device that may sleep. Continuous polling only sends the experiment reads. Extended active window also requests that a compatible device stay active.','The active window is separate from the experiment duration. Neither a request nor a granted window guarantees a continuously enabled radio receiver.'],
  mode:['Operating mode','Idle disables starting experiment reads. Continuous polling performs sequential reads without active-window requests. Extended active window requests StayActiveRequest before reads and can renew it.','Extended mode requires command support to be verified. Selecting Idle is not a passive packet capture; compatibility checks and explicit command queries can still generate traffic.'],
  duration:['Requested active window','How many seconds to request in each StayActiveRequest, from 1 to 300. For example, 60 requests a one-minute active window.','The device returns the duration it promises, which can differ from the request. This does not set the total experiment length; use Duration (minutes) for that.'],
  renew:['Renew active window','When enabled in extended mode, request another active window near the estimated expiry, between experiment reads. It is off by default.','Renewal is not parallel with reads and cannot guarantee uninterrupted activity. Failed requests are retried after at least 30 seconds, and stopping prevents further renewal requests.'],
  check:['Verify command compatibility','Read the selected device ICD AcceptedCommandList when possible to check whether StayActiveRequest is advertised. This check creates device traffic.','If the live check fails, cached information may be displayed with its source and error. Advertised support does not guarantee that a command will succeed with the current permissions, device state, or network conditions.'],
  icd:['ICD compatibility details','ICD refers to support for intermittently connected devices, commonly battery devices that sleep. StayActiveRequest support is checked against the accepted command list.','The endpoint identifies where the cluster is exposed. Idle/active settings, threshold, and routing role are reported by the device. Source distinguishes a live verification from cached discovery; unknown does not mean unsupported.'],
  promised:['Promised active duration','The duration returned by the device in the most recent successful active-window response, displayed in seconds. It may be different from the requested duration.','A dash means no promised duration is available. This is separate from experiment elapsed time and total run duration.'],
  remaining:['Active window remaining','A conservative estimate of the granted active window remaining. The app counts from the request start plus the promised duration, then counts down locally.','This is not a live check that the radio is awake. It is separate from the experiment time remaining and may reach zero while the experiment continues.'],
  sleepError:['Sleep command messages','Shows an error from the latest active-window request, such as a permission issue, unsupported operation, or timeout.','The experiment can still attempt its normal reads after an active-window request fails. An error is not proof that the device received no request.'],
  summary:['Live experiment summary','These metrics describe the current run and update about once per second. They do not describe an older run selected for export.','Read failures include API and timeout failures. Use the graphs, error messages, and exported samples together when comparing conditions.'],
  running:['Experiment state','Running means the local experiment loop is active. Stopped means it has ended or no run is active.','This is the experiment state, not the device availability or whether its radio is currently awake.'],
  total:['Completed reads','The number of completed attempts stored for the current run, including successful and failed attempts.','An unfinished attempt canceled at the overall deadline is not added as a completed sample. CSV exports can contain more rows because each read can include several neighbors.'],
  success:['Success rate','Successful completed reads divided by all completed read attempts, multiplied by 100. A dash means no attempts have completed.','A successful read returned the requested attribute. The percentage is an application read success rate, not a radio packet-delivery measurement.'],
  latency:['Last successful read duration','Elapsed milliseconds for the latest successful read, including the WebSocket connection, server processing, Matter exchange, and possible retransmissions.','This is not a radio-only round-trip time. Failed reads do not replace this value, so it may describe an earlier successful attempt.'],
  experimentElapsed:['Elapsed time','How long the current experiment has been running, measured using a monotonic clock. The value stops increasing when the run ends.','The display is minutes:seconds, or hours:minutes:seconds for longer runs. This is not the duration of a single read.'],
  experimentRemaining:['Experiment time remaining','The selected run duration minus elapsed experiment time. It is available for a running duration-limited experiment.','Read-count mode ends at its completed-read target instead. Do not confuse this value with Active window remaining, which describes a device-granted sleep-management window.'],
  measurements:['Thread neighbor measurements','These graphs show the selected device receiving messages from a chosen Thread neighbor. RSSI and LQI describe that link; read duration describes the app request.','Y-axis limits adjust automatically. The X axis uses actual local read times in duration mode and read sequence in count mode. Gaps indicate failed reads or missing neighbor values.'],
  neighbor:['Thread neighbor','A neighbor is another Thread radio with which the device exchanges messages directly, such as a mesh router or repeater. Its 64-bit address is not the sensor Matter node ID and does not necessarily identify the ZBT-2.','RSSI and LQI are measured by the selected device when receiving frames from that neighbor. Changing this selector changes the displayed link, not the device being tested.'],
  rssi:['Last RSSI graph','RSSI is received signal strength, in dBm, reported by the device for the selected neighbor. Less negative values generally mean a stronger received signal.','The value may be older than the app read. Hover, tap, or focus the graph and use the arrow keys for the exact value and timestamp. The Y axis automatically fits the data, so compare tick labels across runs.'],
  lqi:['Link quality graph','This is Thread link quality in the range 0-3, reported by the device for the selected neighbor. It is not raw IEEE 802.15.4 LQI. Higher values indicate better link quality.','Values can be stale or missing. Hover or tap for the exact reading. Automatic Y-axis scaling emphasizes variation and can differ between runs.'],
  rtt:['Read duration graph','Shows the elapsed milliseconds of successful attribute reads. It includes connection overhead, processing, Matter exchanges, and possible retransmissions; it is not radio-only RTT.','Failed reads appear as gaps rather than zero-duration values. The Y axis fits successful values automatically. Hover for the exact duration, sequence, and timestamp.'],
  neighborTable:['Latest successful neighbor table','Shows the complete neighbor table from the most recent successful read, which may be earlier than the latest attempt if recent reads failed.','Unlike the graphs, this table lists all neighbors returned in that read. A blank table can mean no successful diagnostic read, no neighbors, or a basic-read-only device.'],
  neighborAddress:['Thread neighbor address','The 64-bit Thread address reported for a neighbor. It distinguishes a radio link in this table and is formatted in hexadecimal.','This is not a Home Assistant device ID, a Matter node number, or a reliable human-readable device name.'],
  lastRssi:['Last RSSI','The most recent received-signal-strength value reported by the selected device for frames from this neighbor, in dBm. Less negative usually means stronger.','The report may be stale; reading the table does not necessarily produce a fresh radio measurement.'],
  averageRssi:['Average RSSI','The average received-signal-strength value reported by the device for this neighbor, in dBm. The averaging behavior is defined by the device.','It is not the average of points drawn by this app and may differ from Last RSSI.'],
  tableLqi:['Thread link quality (0-3)','The neighbor link-quality indicator reported by the device. It is displayed as supplied, without inferring it from RSSI.','Compare it together with signal strength, age, errors, and read success rather than treating it as a complete network-quality score.'],
  age:['Neighbor entry age','Age in seconds reported for this neighbor entry. A higher age indicates older neighbor information.','This is separate from the time since the app started or the timestamp when it read the table.'],
  error:['Latest read error','Shows the run-level error, or the error from the latest completed read attempt. A blank message means neither is currently reported.','Errors can come from the API, timeouts, missing attributes, permissions, or device/network conditions; the app cannot determine radio packet loss from the error alone.'],
  commands:['Device commands','Inspect the commands available on each device endpoint and cluster, set their parameters, and send one request at a time. Opening this tab does not invoke a device command.','Commands can change real device state. Review the selected device, support status, parameters, and any displayed effect before sending.'],
  commandDevice:['Command target device','Select the physical Matter device that will receive manual commands. This selection is independent of the experiment device.','The label includes name, area, node, and serial/unique ID when available. Changing it reloads the catalog for that target without sending a device command.'],
  loadCommands:['Refresh cached catalog','Reload known endpoint, cluster, and command information from the Matter Server cache. This does not actively read command lists from the device.','Use this for a quick view or while an experiment is running. It may contain older information or SDK candidates whose support is unconfirmed.'],
  verifyCommands:['Query device commands','Actively read AcceptedCommandList and GeneratedCommandList for the discovered endpoints and clusters. This generates device traffic.','If the query fails, cached data is retained and the error is displayed. Stop an experiment before using this action so the query does not mix with experiment traffic.'],
  commandStatus:['Catalog status','Advertised commands are IDs present in an accepted command list. Unconfirmed candidates come from the local SDK when an accepted list is missing.','Source says whether this view came from cache or an active device query. SDK version identifies the local schema catalog, which can differ from the connected server capabilities.'],
  commandCluster:['Endpoint and cluster','An endpoint is a logical part of a Matter device. A cluster groups related capabilities, such as Identify, DoorLock, or ICD Management. One physical device can have several endpoints and clusters.','The option shows endpoint number, cluster name/ID, and the number of commands in that group. Choosing a group changes which commands can be selected; it does not send anything.'],
  commandName:['Command','Choose an incoming command for the selected endpoint and cluster. The number is its command ID within that cluster.','Advertised means the device lists it, not that every call will succeed. Unconfirmed means support is not known. Parameters, permissions, device state, sleep, and server SDK compatibility still affect execution.'],
  manualCommandName:['Exact Matter Server command name','Use this when an advertised command has no schema in the app SDK. Enter the exact case-sensitive command name that the connected Matter Server recognizes.','An arbitrary name cannot add support to the remote server. Use Advanced JSON for its parameters and check device/vendor documentation for the correct structure.'],
  commandSupport:['Command support','An advertised command is listed by the device. A candidate is known to the SDK but has not been confirmed for this device. A missing schema means the app cannot build a typed form.','Timed invoke required means the protocol needs a timed request window for this command. Known state-changing effects are displayed separately when available.'],
  responses:['Generated device responses','These IDs are messages that the device can generate in response to a command. They are listed separately from incoming commands.','Do not try to send a generated response as a command to the device. A command may also complete without returning a structured payload.'],
  parameters:['Command parameters','Provide the fields for the selected command using the generated form or the Advanced JSON editor. The schema describes types, nested structure, optional fields, and nullable values.','The app validates known types before sending. Device-specific value ranges, units, permissions, and behavior may still be enforced by the device or Matter Server.'],
  payloadMode:['Parameter editor','Form gives individual fields from the SDK schema. Advanced JSON lets you provide the complete payload object directly and is used for commands without a known schema.','Switching editors does not convert values between them. Use Preview request to inspect the payload that the currently selected editor will send.'],
  commandPayloadJson:['Command JSON object','Enter the command payload as a JSON object, for example {"identifyTime":10}. Use the exact field names and structure shown in the full parameter schema.','Use decimal strings for 64-bit integers to avoid browser rounding, and base64 strings for bytes. null, an omitted key, and an empty string have different meanings.'],
  schema:['Full parameter schema','Shows the SDK field names, types, enum options, nested fields, and optional/nullable markers for this command. Use it when filling complex JSON objects or arrays.','This is a structural description, not a full device manual. An unknown command requires an exact name and vendor/server-specific payload information.'],
  commandTimeout:['Command timeout','How long to wait for the command interaction, from 2 to 120 seconds. The app also allows a small connection overhead around that wait.','A timeout does not prove that the device did not execute the command. No automatic retry is made. This is different from the Timed invoke protocol window.'],
  commandTimed:['Timed invoke window','The protocol window, in milliseconds, used when a command requires a timed invocation. Allowed values: 1 to 65535. If left blank for a required command, the app uses 1000 ms.','This controls the timed-request exchange, not the total experiment duration or how long the device action runs. Command timeout is the separate wait for a response.'],
  previewCommand:['Preview request','Build and display the selected target, endpoint, cluster, command name/ID, parameters, and timeout settings. No command is sent.','Use this to check the request before sending. Missing or invalid form values are reported here so you can correct them.'],
  sendCommand:['Send command','Send exactly one request to the selected device using the current command and parameter editor. There is no automatic command sequence or retry.','Commands may change device state or connectivity. The action is unavailable during an experiment or another manual command. The returned response does not itself verify the physical result.'],
  commandMessage:['Command messages','Shows local form-validation messages, send progress, completion, or an API/interaction error for the current request.','A timeout or unconfirmed response can leave the remote outcome unknown. Review the result and device state before deciding whether to send another request.'],
  commandRequest:['Request preview','The exact app request prepared from the selected device, command, payload, and timeouts. Previewing it does not send it.','Large integer form values may appear as decimal strings; the backend validates and normalizes known integer fields before forwarding them.'],
  result:['Command result','Displays the latest returned JSON payload or error. A null result can mean a command completed without a structured response. Elapsed milliseconds measure the whole local command request.','Check the device state when the physical effect matters. A successful response is not a separate verification that a lock moved, a light changed, or a setting took effect.'],
  history:['Page history','Keeps up to 20 successful command responses from this page, with command name, time, and duration. Expand an entry to inspect its JSON payload.','This history is not persisted and clears when the page reloads. The current result area can also show errors; failed attempts are not added to this response history.'],
 };
 const deviceDetails={
  'Home Assistant name':['The name configured in Home Assistant, preferring a user-assigned name. Use distinct names for sensors of the same model.'],
  'Area':['The area assigned to this device in Home Assistant. It helps distinguish locations but is not a distance measurement.'],
  'Matter node':['The device node ID within the connected Matter fabric. Another fabric can use the same node number; it is not a serial number.'],
  'Manufacturer':['The manufacturer name reported by the device, with Home Assistant metadata used as a fallback.'],
  'Model / product':['The product/model name. Multiple physical devices can share this value, so also check the serial number, node, name, or area.'],
  'Matter node label':['The device label reported through Matter. It can differ from the name assigned in Home Assistant.'],
  'Serial number':['The serial number reported by the device or HA. It can help distinguish identical models or match a printed label when provided.'],
  'Unique ID':['The unique identifier reported by the device through Matter. It is separate from the Matter node number and may be absent.'],
  'Operational instance ID':['The compressed fabric ID combined with the node ID, in hexadecimal. The app uses this fabric-and-node identity to match the correct HA device.'],
  'Vendor ID':['The numeric Matter vendor identifier. It identifies a vendor, not an individual physical device.'],
  'Product ID':['The numeric Matter product identifier. Devices of the same product can share it.'],
  'Firmware':['The software version string or number reported by the device. Version differences can affect diagnostics and command support.'],
  'Hardware':['The hardware version string or number reported by the device. It identifies a revision rather than a unique unit.'],
  'Availability':['The last availability reported by the Matter Server. It is not a live radio test or a guarantee that a battery device is currently awake.'],
  'Read attribute (endpoint/cluster/attribute)':['The Matter attribute path used by the experiment, written as endpoint/cluster/attribute IDs. Thread diagnostic devices use the neighbor table; other readable devices use a basic attribute.'],
 };
 const typeHelp={
  integer:'Enter a whole number in decimal notation. Large IDs can stay as decimal strings so the browser does not round 64-bit values.',
  number:'Enter a finite numeric value. Use a decimal point for fractions.',
  enum:'Choose one of the listed names and numeric values. The number is the enum value sent in the payload.',
  boolean:'Choose true or false. These are boolean values, not the text strings "true" and "false".',
  bytes:'Enter the raw byte value encoded as base64. For example, ASCII text 1234 becomes MTIzNA==; do not enter a hexadecimal string unless you first encode its bytes correctly.',
  string:'Enter the exact text value. An empty string is a provided text value, not an omitted field.',
  object:'Enter a JSON object using the exact nested keys and types in the full parameter schema.',
  array:'Enter a JSON array with items matching the full parameter schema.',
  json:'Provide a valid JSON value with the structure expected by the device and connected Matter Server.',
 };
 const content=new WeakMap();let sequence=0,activeButton=null;
 const dialog=document.createElement('dialog');dialog.id='helpDialog';dialog.className='help-dialog';
 dialog.setAttribute('aria-labelledby','helpDialogTitle');
 dialog.innerHTML='<div class="help-dialog-heading"><h2 id="helpDialogTitle"></h2><button id="helpClose" type="button" aria-label="Close information">Close</button></div><div id="helpDialogBody"></div>';
 document.body.append(dialog);
 const close=()=>dialog.close();
 dialog.querySelector('#helpClose').addEventListener('click',close);
 dialog.addEventListener('close',()=>{
  if(activeButton){activeButton.setAttribute('aria-expanded','false');if(activeButton.isConnected)activeButton.focus({preventScroll:true})}
  activeButton=null;
 });
 dialog.addEventListener('click',event=>{
  if(event.target!==dialog)return;
  const rect=dialog.getBoundingClientRect();
  if(event.clientX<rect.left||event.clientX>rect.right||event.clientY<rect.top||event.clientY>rect.bottom)close();
 });
 function button(entry,forId){
  const element=document.createElement('button');element.type='button';element.className='info-button';
  configure(element,entry,forId);return element;
 }
 function configure(element,entry,forId){
  content.set(element,entry);const title=(typeof entry==='string'?entries[entry]:entry)[0];
  element.textContent='i';element.setAttribute('aria-label','Information about '+title);
  element.setAttribute('title','About '+title);element.setAttribute('aria-haspopup','dialog');
  element.setAttribute('aria-controls','helpDialog');element.setAttribute('aria-expanded','false');
  if(forId)element.dataset.helpFor=forId;
 }
 document.addEventListener('click',event=>{
  const trigger=event.target.closest('button.info-button');
  if(!trigger||!content.has(trigger))return;
  event.preventDefault();event.stopPropagation();
  const entry=content.get(trigger),resolved=typeof entry==='string'?entries[entry]:entry;
  dialog.querySelector('#helpDialogTitle').textContent=resolved[0];
  const body=dialog.querySelector('#helpDialogBody');body.replaceChildren();
  for(const text of resolved.slice(1)){const p=document.createElement('p');p.textContent=text;body.append(p)}
  activeButton=trigger;trigger.setAttribute('aria-expanded','true');
  if(!dialog.open)dialog.showModal();
  dialog.querySelector('#helpClose').focus();
 });
 function control(element,entry){
  if(!element||element.dataset.hasInfo)return;
  element.dataset.hasInfo='true';
  if(!element.id)element.id='help-control-'+(++sequence);
  const oldLabel=element.closest('label');
  const wrapper=document.createElement('div');wrapper.className='help-field';
  const caption=document.createElement('div');caption.className='field-heading';
  let label=oldLabel;
  if(oldLabel){
   for(const attribute of [...oldLabel.attributes]){
    if(attribute.name==='for')continue;
    wrapper.setAttribute(attribute.name,attribute.value);oldLabel.removeAttribute(attribute.name);
   }
   wrapper.classList.add('help-field');oldLabel.replaceWith(wrapper);element.remove();
  }else{
   label=document.createElement('label');
   label.textContent=element.getAttribute('aria-label')||'Value mode';
   element.replaceWith(wrapper);
  }
  label.htmlFor=element.id;caption.append(label,button(entry,element.id));wrapper.append(caption,element);
 }
 function heading(element,entry,forId){
  if(!element)return;
  const row=document.createElement('div');row.className='help-heading';
  element.replaceWith(row);row.append(element,button(entry,forId));
 }
 function action(element,entry){
  if(!element)return;
  const wrapper=document.createElement('span');wrapper.className='help-action';
  if(element.tagName==='A')wrapper.classList.add('link-help');
  element.replaceWith(wrapper);wrapper.append(element,button(entry,element.id));
 }
 function readout(id,entry,title){
  const element=document.getElementById(id);if(!element)return;
  const row=document.createElement('div');row.className='field-heading readout-heading';
  const label=document.createElement('span');label.textContent=title||entries[entry][0];
  row.append(label,button(entry,id));element.before(row);
 }
 function metric(id,entry){
  const value=document.getElementById(id);if(!value)return;
  const row=document.createElement('div');row.className='metric-heading';
  for(const child of [...value.parentElement.childNodes]){
   if(child===value)break;
   row.append(child);
  }
  row.append(button(entry,id));value.before(row);
 }
 function details(element,entry){
  if(!element)return;
  const row=document.createElement('div');row.className='help-details';
  element.replaceWith(row);row.append(element,button(entry));
 }
 function deviceDetail(dt,label){
  const explanation=deviceDetails[label];if(!explanation)return;
  dt.classList.add('help-caption');dt.append(button([label,...explanation]));
 }
 function parameter(group,field,command,cluster){
  const title=field.name+' parameter';
  const text=['This is the "'+field.name+'" payload field of '+(command.name||'the selected command')+'.',
   typeHelp[field.kind]||typeHelp.json,
   field.optional?'You may omit this field. Omission is different from sending null or an empty value.':'This field must be supplied for the command.',
   ...(field.nullable?['This field accepts null. Use the value-mode selector to send null explicitly.']:[]),
   ...('minimum' in field?['The SDK specifies a minimum value of '+field.minimum+'.']:[])];
  if(cluster?.cluster_id===3&&command.id===0&&field.name==='identifyTime')text.unshift('How long, in seconds, the device should identify itself, if it supports a visible or audible identification behavior.');
  if(cluster?.cluster_id===70&&command.id===3&&field.name==='stayActiveDuration')text.unshift('The requested active duration in milliseconds. For example, 60000 requests 60 seconds; the device reports what it promises.');
  control(group.querySelector('.parameter-value'),[title,...text]);
  const mode=group.querySelector('.field-mode');
  if(mode)control(mode,['Value mode for '+field.name,'Provide value includes your entered value in the request. Omit parameter leaves the key out when it is optional. Send null includes an explicit JSON null when allowed.','These choices have different meanings. The value input is disabled when it is not used.']);
 }
 function install(){
  heading(document.querySelector('header h1'),'app');
  const nav=document.querySelector('nav.tabs'),navRow=document.createElement('div');navRow.className='help-navigation';
  nav.replaceWith(navRow);navRow.append(nav,button('navigation','overviewTab networkMapTab batteryTab experimentTab commandsTab commissioningTab'));
  const allHeadings=[...document.querySelectorAll('main h2')];
  const sectionHelp=['configuration','sleep','measurements','rssi','lqi','rtt','neighborTable','commands','parameters','result'];
  allHeadings.forEach((element,index)=>heading(element,sectionHelp[index],['','','','rssi','lqi','rtt','','','',''][index]||undefined));
  heading(document.querySelector('#deviceInfo h3'),'identification');
  const summary=document.getElementById('running').closest('section'),title=document.createElement('h2');
  title.textContent='Live experiment summary';summary.prepend(title);heading(title,'summary');
  for(const id of ['device','limitKind','durationMinutes','count','distance','environment','interval','timeout','mode','duration','renew',
                   'commandDevice','commandCluster','commandName','manualCommandName','payloadMode','commandPayloadJson','commandTimeout','commandTimed']){
   control(document.getElementById(id),id);
  }
  for(const id of ['refresh','start','stop','export','sleepExport','check','loadCommands','verifyCommands','previewCommand','sendCommand']){
   action(document.getElementById(id),id);
  }
  action(document.getElementById('haDevice'),['Open device in Home Assistant','Open the matched Home Assistant device configuration page in a new tab to check its name, area, entities, and device details.','The link is available only when the app can match the Matter fabric and node to a Home Assistant device.']);
  for(const id of ['promised','remaining','running','total','success','latency','experimentElapsed','experimentRemaining'])metric(id,id);
  for(const [id,key] of [['experimentProgress','progress'],['message','messages'],['icd','icd'],['sleepError','sleepError'],
                         ['error','error'],['commandStatus','commandStatus'],['commandSupport','commandSupport'],
                         ['commandMessage','commandMessage'],['commandRequest','commandRequest']])readout(id,key);
  const existing=[['sessionHelp','sessions','sessions'],['neighborHelp','neighbor','neighbor']];
  for(const [target,key,id] of existing){
   const trigger=document.querySelector('[data-help="'+target+'"]');
   configure(trigger,key,id);trigger.type='button';
  }
  const headerKeys=['neighborAddress','lastRssi','averageRssi','tableLqi','age'];
  document.querySelectorAll('th').forEach((th,index)=>{th.scope='col';const label=document.createElement('span');label.className='table-header-help';while(th.firstChild)label.append(th.firstChild);label.append(button(headerKeys[index]));th.append(label)});
  for(const [id,key] of [['commandResponses','responses'],['commandSchema','schema'],['commandHistory','history']])details(document.getElementById(id).closest('details'),key);
 }
 window.AppHelp={deviceDetail,parameter,button,control,action,heading};
 install();
})();
