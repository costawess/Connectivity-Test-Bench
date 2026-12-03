/* Modular, theme-aware experiment workspace. No device commands are sent by this UI automatically. */
(()=>{
'use strict';
const byId=id=>document.getElementById(id);
const help=window.AppHelp;
const el=(tag,text,className)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;if(className)n.className=className;return n};
const folds=new Map();
const state={config:null,document:null,metrics:{},groups:{},devices:[],status:null,pausedView:false,history:[],busy:false,saveChain:Promise.resolve(),timer:null,conditionTimer:null,caps:null};
const old=byId('experimentPanel'),legacy=el('details',null,'legacy-tools'),legacySummary=el('summary','Single-device compatibility tools');
legacy.append(legacySummary);while(old.firstChild)legacy.append(old.firstChild);
const root=el('div');root.id='framework';old.append(root,legacy);
const notice=el('p',null,'framework-notice');notice.id='frameworkNotice';notice.setAttribute('role','status');root.append(notice);
const configSection=el('section');root.append(configSection);
const configDetails=el('details');configDetails.id='advancedConfiguration';configDetails.open=true;
const configSummary=el('summary','Experiment Configuration');configSection.append(configDetails);configDetails.append(configSummary);
const configInfo=el('div',null,'section-info');configInfo.append(info('Experiment Configuration','Expand to choose profiles, devices, metrics, acquisition sources, metadata, recording, and visualization. Collapsing keeps a compact summary visible and does not change acquisition.'));configSection.prepend(configInfo);
const summaryText=el('p',null,'compact-summary');configSummary.append(summaryText);
const forms=el('div');configDetails.append(forms);
let fieldCounter=0;
function info(title,text){return help.button([title,text])}
function textRow(label,node,explanation){
 const wrap=el('div',null,'help-field'),head=el('div',null,'field-heading'),caption=el('label',label);
 if(!node.id)node.id='framework-field-'+(++fieldCounter);
 caption.htmlFor=node.id;head.append(caption,info(label,explanation));wrap.append(head,node);return wrap;
}
function makeButton(label,description,fn,parent){
 const button=el('button',label);button.type='button';button.onclick=()=>perform(fn);parent.append(button);help.action(button,[label,description]);return button;
}
function section(parent,title,description,open=false){
 const details=el('details',null,'framework-section'),summary=el('summary',title),body=el('div',null,'framework-section-body');
 details.open=parent.closest('#frameworkDashboard')&&folds.has(title)?folds.get(title):open;details.dataset.sectionTitle=title;details.append(summary,body);parent.append(details);
 const explanation=el('div',null,'section-info');explanation.append(info(title,description));body.append(explanation);
 return body;
}
function select(options){const n=el('select');for(const [v,t] of options){const o=el('option',t);o.value=v;n.append(o)}return n}
function input(type='text'){const n=el('input');n.type=type;return n}
function currentConfig(){return JSON.parse(JSON.stringify(state.config))}
function assign(path,value){
 const keys=path.split('.');let target=state.config;
 for(const k of keys.slice(0,-1))target=target[k];
 target[keys.at(-1)]=value;
}
function valueAt(path){return path.split('.').reduce((o,k)=>o?.[k],state.config)}
function setting(parent,path,label,description,type='text',options=null,range=null){
 const n=type==='select'?select(options):type==='textarea'?el('textarea'):input(type);
 n.dataset.setting=path;n.id='fw-'+path.replaceAll('.','-');
 if(range){if(range[0]!=null)n.min=range[0];if(range[1]!=null)n.max=range[1];n.step=range[2]||'any'}
 parent.append(textRow(label,n,description));
 n.addEventListener('change',()=>{
  let value=n.type==='checkbox'?n.checked:n.type==='number'?(n.value===''&&path.startsWith('conditions.')?null:Number(n.value)):n.value;
  assign(path,value);scheduleSave();
  if(path.startsWith('conditions.')&&active())scheduleConditions();
  updateSummary();
 });
 return n;
}
function groupGrid(parent){const g=el('div',null,'grid');parent.append(g);return g}
function active(){return ['Starting','Running','Paused'].includes(state.status?.run?.state)}
async function call(op,body){
 const response=await fetch('api/framework/'+op,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const data=await response.json();if(!response.ok)throw Error(data.error||response.status);return data;
}
async function perform(fn){
 try{notice.textContent='';await fn()}catch(error){notice.textContent=error.message}
}
function scheduleSave(){clearTimeout(state.timer);notice.textContent='Unsaved configuration changes';state.timer=setTimeout(()=>perform(save),400)}
async function save(){
 clearTimeout(state.timer);
 const config=currentConfig(),name=state.document.selected;
 state.saveChain=state.saveChain.catch(()=>{}).then(()=>call('config',{action:'save',name,config}));
 await state.saveChain;notice.textContent='Configuration saved on the server';
}
function scheduleConditions(){
 clearTimeout(state.conditionTimer);
 state.conditionTimer=setTimeout(()=>perform(async()=>{await call('conditions',{conditions:currentConfig().conditions});await poll()}),400);
}
function download(name,data,mime='application/json'){
 const url=URL.createObjectURL(new Blob([data],{type:mime})),a=el('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function applyConfiguration(){
 for(const n of root.querySelectorAll('[data-setting]')){
  const value=valueAt(n.dataset.setting);
  if(n.type==='checkbox')n.checked=value===true;else n.value=value??'';
 }
 for(const n of root.querySelectorAll('[data-metric]'))n.checked=state.config.metrics.includes(n.dataset.metric);
 for(const n of root.querySelectorAll('[data-node]'))n.checked=state.config.device_ids.includes(n.dataset.node);
 profileSelect.replaceChildren();
 for(const name of Object.keys(state.document.profiles)){const o=el('option',name);o.value=name;profileSelect.append(o)}
 profileSelect.value=state.document.selected;profileName.value=state.document.selected;
 updateSummary();renderMetricSupport();renderDashboard(true);
}
function updateSummary(){
 const c=state.config;if(!c)return;
 const devices=state.devices.filter(d=>c.device_ids.includes(d.id)).map(d=>d.name+' (#'+d.id+')');
 const groups=[...new Set(c.metrics.map(k=>state.metrics[k].group))].map(k=>state.groups[k]);
 summaryText.textContent=(groups.join(', ')||'No metrics enabled')+' | '+(devices.join(', ')||'No device selected')+
  ' | '+c.interval+' s requested | '+(c.termination==='manual'?'Manual stop':c.limit_kind==='time'?c.duration_minutes+' min':c.count+' reads')+' | '+(state.status?.run?.state||'Idle');
 const timed=c.limit_kind==='time';
 byId('fw-duration_minutes').closest('.help-field').hidden=!timed||c.termination==='manual';
 byId('fw-count').closest('.help-field').hidden=timed||c.termination==='manual';
 for(const n of forms.querySelectorAll('input,select,textarea,button')){
  if(n.classList.contains('info-button'))continue;
  const condition=n.dataset.setting?.startsWith('conditions.');
  n.disabled=active()&&!condition;
 }
 // Metadata remains editable during acquisition and is recorded as an event.
}
const profiles=section(forms,'General Settings','Set acquisition timing, experiment limits, and persistent profiles. Settings are saved in /data/config.json. Auto Resume is off by default.',true);
const profileGrid=groupGrid(profiles),profileSelect=select([]),profileName=input();
profileGrid.append(textRow('Saved profile',profileSelect,'Choose a server-stored profile. Loading a profile changes settings, not physical device state.'),textRow('Profile name',profileName,'Use this name when saving, duplicating, or renaming a profile. Preset profiles can also be modified.'));
const profileActions=el('div',null,'actions');profiles.append(profileActions);
makeButton('Load Configuration','Load the selected profile from the persistent server configuration.',async()=>{
 clearTimeout(state.timer);await state.saveChain;
 state.document=await call('config',{action:'select',name:profileSelect.value});state.config=state.document.profiles[state.document.selected];applyConfiguration();
},profileActions);
makeButton('Save Configuration','Save the current settings under the profile name. Every valid setting change is also automatically saved.',async()=>{
 clearTimeout(state.timer);await state.saveChain;state.document=await call('config',{action:'save',name:profileName.value,config:currentConfig()});
 state.config=state.document.profiles[state.document.selected];applyConfiguration();notice.textContent='Profile saved on the server';
},profileActions);
makeButton('Duplicate Profile','Create a named copy using the Profile name field.',async()=>{
 if(state.document.profiles[profileName.value])throw Error('Choose a new profile name for the duplicate');
 state.document=await call('config',{action:'duplicate',name:profileName.value,config:currentConfig()});applyConfiguration();
},profileActions);
makeButton('Rename Profile','Rename the currently loaded profile using the Profile name field.',async()=>{
 state.document=await call('config',{action:'rename',name:state.document.selected,new_name:profileName.value});applyConfiguration();
},profileActions);
makeButton('Delete Profile','Delete the loaded configuration profile. Recorded experiments are kept. At least one profile must remain.',async()=>{
 state.document=await call('config',{action:'delete',name:state.document.selected});state.config=state.document.profiles[state.document.selected];applyConfiguration();
},profileActions);
makeButton('Restore Defaults','Restore default settings for the current form: five minutes, sequential one-second polling. Save to persist them.',async()=>{
 state.document=await call('config',{action:'defaults',name:state.document.selected});state.config=state.document.profiles[state.document.selected];applyConfiguration();
},profileActions);
const importInput=input('file');importInput.accept='.json,application/json';importInput.hidden=true;profiles.append(importInput);
makeButton('Import Profile JSON','Import one exported profile. Schema validation runs on the server; incompatible settings are rejected.',()=>importInput.click(),profileActions);
importInput.onchange=()=>perform(async()=>{
 const file=importInput.files[0];if(!file)return;if(file.size>1000000)throw Error('Profile file exceeds 1 MB');
 const data=JSON.parse(await file.text());
 state.document=await call('config',{action:'import',name:data.name||profileName.value,config:data.config||data});
 state.config=state.document.profiles[state.document.selected];applyConfiguration();importInput.value='';
});
makeButton('Export Profile JSON','Download the loaded profile, including schema version. This does not export measurements.',()=>{
 download('experiment-profile.json',JSON.stringify({schema_version:1,name:state.document.selected,config:currentConfig()},null,2));
},profileActions);
const generalGrid=groupGrid(profiles);
for(const [key,label,description,type,range] of [
 ['name','Experiment name','Human-readable name saved with the run.','text'],
 ['description','Description','Describe the experiment objective and protocol.','textarea'],
 ['interval','Polling interval (s)','Requested start-to-start interval per device. Minimum 0.1 s. Actual intervals may be longer because of request duration, concurrency limits, and controller load.','number',[.1,3600,.1]],
 ['radio_interval','Radio diagnostics interval (s)','Acquire enabled Thread diagnostic attributes at this independent cadence. Reliability/timing probes may run more often. Disabled diagnostic groups produce no diagnostic reads.','number',[.1,3600,.1]],
 ['timeout','Request timeout (s)','Maximum local wait per Matter request. A timeout does not prove a radio packet was lost.','number',[.1,120,.1]],
 ['concurrency','Maximum concurrent requests','Global in-flight request limit when controlled concurrent polling is enabled. Requests to each device remain sequential.','number',[1,16,1]],
 ['allow_concurrent','Allow controlled concurrent polling','Off by default: one request at a time across devices. Enable to use the configured global concurrency limit.','checkbox'],
 ['duration_minutes','Experiment duration (minutes)','Default 5 minutes. Uses a monotonic acquisition clock, including warm-up and excluding user pause time.','number',[.01,1440,.01]],
 ['count','Maximum remote requests','Read-count limit across all selected devices; includes warm-up and failed requests. In-flight requests finish unless the duration or Stop cancels their local wait.','number',[1,10000000,1]],
 ['warmup_seconds','Warm-up period (s)','Warm-up samples are recorded and marked, but excluded from aggregate statistics. Warm-up counts toward the duration and request limit.','number',[0,3600,1]],
 ['max_samples','Safety sample limit','Maximum acquired sample records across devices. Applies even to manual termination.','number',[1,10000000,1]],
 ['rolling_window','Rolling statistics window (samples/device)','Number of recent non-warm-up observations per device used for rolling statistics.','number',[2,5000,1]],
 ['auto_resume','Auto Resume after restart','Opt-in: if acquisition was interrupted, start a new linked run with the last saved selected profile after restart. Requests may be sent automatically when enabled.','checkbox']
])setting(generalGrid,key,label,description,type,null,range);
setting(generalGrid,'termination','Termination','Automatic stops at the selected limit. Manual continues until Stop or the safety sample cap.','select',[['automatic','Automatic'],['manual','Manual']]);
setting(generalGrid,'limit_kind','Stop condition','Choose elapsed duration or the total number of remote requests across selected devices.','select',[['time','Run duration'],['reads','Number of reads']]);
setting(generalGrid,'acquisition.active','Active Matter reads','Send genuine remote Matter attribute reads for enabled measurements. Disable for cache-only/passive operation.','checkbox');
setting(generalGrid,'acquisition.cache','Read Matter Server cache','Take clearly labeled cache snapshots when no remote read is scheduled. Cache snapshots do not count as successful remote requests and are excluded from remote latency.','checkbox');
setting(generalGrid,'acquisition.reports','Listen to existing Matter reports','Receive attribute-update events through the Matter Server start_listening interface. This does not install new device subscriptions or send remote reads. Update timestamps are receipt times, not proof of a new RF measurement.','checkbox');
const deviceSection=section(forms,'Device Selection','Select multiple Matter devices. Each device has independent statistics. Reliable fabric and node mappings are used; IDs are never guessed to be MAC addresses.',true);
const deviceList=el('div',null,'device-checklist');deviceSection.append(deviceList);
forms.prepend(deviceSection.closest('details'));
const deviceActions=el('div',null,'actions');deviceSection.append(deviceActions);
makeButton('Refresh devices and capabilities','Refresh the Matter/HA inventory and inspect cached diagnostic capabilities. It does not execute commands on devices.',async()=>{await loadDevices();await inspectCapabilities(false)},deviceActions);
const metricBodies={};
for(const [key,title,description] of [
 ['radio','Radio Performance','RSSI is receiver-side and neighbor-specific. Thread link quality is 0-3. Unsupported noise, raw LQI, and spectrum metrics remain N/A.'],
 ['reliability','Communication Reliability','Application read outcomes are independent of radio packet delivery ratio. Failure thresholds classify observed outages.'],
 ['timing','Timing Performance','Remote-read durations include Matter Server connection/controller overhead. Cumulative and rolling statistics are separate. These are not radio-only RTT measurements.'],
 ['thread','Thread Network Stability','Only reported neighbor links and route tables are shown. Parent identity and topology paths are not inferred from proximity.'],
 ['icd','ICD and Sleep Management','Matter ICD and Thread sleepy-device behavior are distinct. Polling does not force wake-up; unsupported StayActiveRequest is blocked.']
]){
 metricBodies[key]=section(forms,title,description);
 const actions=el('div',null,'actions');metricBodies[key].append(actions);
 for(const enabled of [true,false])makeButton(enabled?'Enable All':'Disable All','Set every metric checkbox in this section. Unsupported measurements remain N/A.',()=>{
  const keys=Object.keys(state.metrics).filter(k=>state.metrics[k].group===key);
  state.config.metrics=enabled?[...new Set([...state.config.metrics,...keys])]:state.config.metrics.filter(k=>!keys.includes(k));
  applyConfiguration();scheduleSave();
 },actions);
 const metricList=el('div',null,'metric-checklist');metricList.dataset.metricGroup=key;metricBodies[key].append(metricList);
}
const radioGrid=groupGrid(metricBodies.radio);
setting(radioGrid,'acquisition.radio','Acquire device diagnostics','Read only enabled, advertised Thread/ICD diagnostic attributes. Off means no active radio-diagnostic reads.','checkbox');
setting(radioGrid,'acquisition.otbr','Collect global OTBR diagnostics','Read-only snapshots through a configured OTBR REST endpoint. Global Border Router values are displayed separately from device values.','checkbox');
setting(radioGrid,'otbr_url','OTBR REST origin (optional)','Example http://core-openthread-border-router:8081. Requires an enabled reachable REST API. This app cannot assume shell access to the OTBR container.');
const reliabilityGrid=groupGrid(metricBodies.reliability);
setting(reliabilityGrid,'failure_threshold','Unavailable after consecutive failures','Number of failed remote requests needed to classify an observed application outage. The outage begins at the first failure in that run.','number',null,[1,1000,1]);
const sleepGrid=groupGrid(metricBodies.icd);
setting(sleepGrid,'mode','Operating mode','Idle sends no active Matter reads. Continuous Polling sends enabled reads. Extended Active Mode requests an advertised ICD active window.','select',[['idle','Idle (no active polling)'],['polling','Continuous Polling'],['extended','Extended Active Mode']]);
setting(sleepGrid,'duration_ms','Requested active duration (ms)','StayActiveRequest duration, separate from the experiment duration. 60000 ms is 60 seconds. The device may promise a shorter duration.','number',null,[1000,300000,1000]);
setting(sleepGrid,'renew','Renew active window','Opt-in renewal between reads. Failed attempts are rate limited. A promise does not establish a continuously enabled receiver.','checkbox');
const conditions=section(forms,'Experimental Conditions','Metadata annotations describe the physical experiment. Editing a condition during acquisition records a timestamped event and applies it to later samples.');
const conditionGrid=groupGrid(conditions);
for(const [key,label,type] of [
 ['distance_m','Device to Border Router distance (m)','number'],['device_distance_m','Distance between devices (m)','number'],
 ['environment','Environment type','text'],['line_of_sight','LOS / NLOS','text'],['obstacles','Number of obstacles','number'],
 ['obstacle_material','Obstacle material','text'],['device_orientation','Device orientation','text'],['antenna_orientation','Antenna orientation','text'],
 ['device_height_m','Device height (m)','number'],['border_router_height_m','Border Router height (m)','number'],
 ['transmit_power_dbm','Transmission power (dBm, if known)','number'],['thread_channel','Recorded Thread channel','number'],
 ['power_source','Device power source','text'],['battery_percent','Battery level (%)','number'],
 ['temperature_c','Temperature (C)','number'],['humidity_percent','Humidity (%)','number'],
 ['location','Experiment location','text'],['operator','Operator name','text'],['notes','Custom notes','textarea']
])setting(conditionGrid,'conditions.'+key,label,'User-recorded experimental metadata. This value is an annotation, not an automatically measured sensor value. Changes during a run become timestamped events.',type);
const recording=section(forms,'Data Recording and Export','SQLite data and configuration live in /data. Retention is disabled by default; enabling it explicitly removes old framework experiments.');
const recordingGrid=groupGrid(recording);
setting(recordingGrid,'record','Automatically record raw measurements','On by default. Off retains only the bounded live buffer and summaries until restart; exact cumulative disk-backed latency percentiles and historical raw exports are unavailable. Session metadata and event logs remain stored.','checkbox');
setting(recordingGrid,'retention_days','Retention (days; 0 = keep indefinitely)','Explicit deletion policy for completed framework sessions older than this many days. Zero preserves all sessions. Older compatibility-tool sessions are never deleted by this policy.','number',null,[0,36500,1]);
const visual=section(forms,'Visualization Settings','Disable individual dashboard components to reduce rendering work. Pausing the visualization does not pause acquisition.');
const visualGrid=groupGrid(visual);
setting(visualGrid,'chart_window','Chart time window (s)','Only this recent interval is initially visible. Zoom with the wheel or controls; drag to pan. The live buffer contains up to 2000 samples across devices. Historical exports contain all recorded rows.','number',null,[1,86400,1]);
for(const [key,label] of [['cards','KPI cards'],['charts','Live time-series charts'],['rolling','Rolling statistics'],['histogram','Latency histogram'],['cdf','Latency CDF'],['rssi_distribution','RSSI distribution'],['success','Success rate over time'],['timeline','Connectivity and outage timeline'],['topology','Reported Thread topology']])
 setting(visualGrid,'visualizations.'+key,label,'Toggle this visualization. Disabling visualization does not disable acquisition; use the metric and acquisition checkboxes to control device traffic.','checkbox');
const allActions=el('div',null,'actions');forms.append(allActions);
for(const enabled of [true,false])makeButton(enabled?'Enable All Metrics':'Disable All Metrics','Toggle all metric checkboxes. Acquisition sources can be configured independently.',()=>{
 state.config.metrics=enabled?Object.keys(state.metrics):[];applyConfiguration();scheduleSave();
},allActions);
const controlSection=el('section');root.append(controlSection);
const controlHeading=el('h2','Experiment controls');controlSection.append(controlHeading);help.heading(controlHeading,['Experiment controls','Start, pause, resume, stop, and annotate acquisition. Configuration changes affecting requests are locked during a run. Conditions remain editable and logged.']);
const controlBar=el('div',null,'actions experiment-control-bar');controlSection.append(controlBar);
const buttons={};
for(const [op,label,description] of [
 ['start','Start Experiment','Save settings and start a new multi-device run. No active requests are sent until you start, unless Auto Resume was explicitly enabled.'],
 ['pause','Pause Experiment','Stop scheduling new acquisition requests. In-flight requests may finish. The duration clock pauses.'],
 ['resume','Resume Experiment','Continue acquisition and the duration clock.'],
 ['stop','Stop Experiment','Cancel local acquisition waits and prevent new requests. A request already delivered remotely may still complete.'],
 ['reset','Reset Statistics','Clear the current live view after stopping. Saved experiments remain in history.'],
 ['save','Save Experiment','Save the current session metadata and add a timestamped save event. Raw records are committed after each acquired sample when recording is enabled.']
]){
 buttons[op]=makeButton(label,description,async()=>{
  if(op==='start'){await save();await call(op,{config:currentConfig()})}else await call(op,{});
  await poll();await loadHistory();
 },controlBar);
}
const eventInput=input();eventInput.placeholder='Device moved, obstacle added, connection lost...';
controlSection.append(textRow('Event marker',eventInput,'Describe an observed physical or network event. Adding the marker records the current UTC time.'));
makeButton('Add Event Marker','Add a timestamped note to the current experiment and its charts/exports.',async()=>{
 await call('event',{text:eventInput.value});eventInput.value='';await poll();
},controlBar);
makeButton('Export Results','Download a complete ZIP package of the current experiment: raw CSV/JSON, statistics, configuration, devices, capabilities, events, and metric definitions. Choose other formats in the history section.',()=>{
 if(!state.status?.run)throw Error('Start or load an experiment first');
 location.href='api/framework/export?id='+encodeURIComponent(state.status.run.id)+'&format=zip';
},controlBar);
const pauseView=makeButton('Pause visualization','Freeze dashboard rendering while acquisition and recording continue. Experiment controls remain live.',()=>{
 state.pausedView=!state.pausedView;pauseView.textContent=state.pausedView?'Resume visualization':'Pause visualization';if(!state.pausedView)renderDashboard(true);
},controlBar);
const liveState=el('p');liveState.setAttribute('role','status');controlSection.append(liveState);
const dashboard=el('div');dashboard.id='frameworkDashboard';root.append(dashboard);
dashboard.addEventListener('click',event=>{if(event.target.closest('summary'))requestAnimationFrame(()=>renderDashboard(true))});
let resizeTimer;window.addEventListener('resize',()=>{clearTimeout(resizeTimer);resizeTimer=setTimeout(()=>renderDashboard(true),120)});
const historySection=el('section');root.append(historySection);
const historyHeading=el('h2','Experiment history and export');historySection.append(historyHeading);help.heading(historyHeading,['Experiment history and export','Load saved multi-device sessions after a restart. CSV contains raw rows; JSON and ZIP include configuration, devices, capabilities, metrics, events, and aggregate statistics. Older runs remain in the compatibility tools.']);
const historySelect=select([]);historySection.append(textRow('Recorded experiment',historySelect,'Select a historical session by name, time, state, and device IDs.'));
const historyActions=el('div',null,'actions');historySection.append(historyActions);
makeButton('Refresh history','Read saved session metadata and storage usage.',loadHistory,historyActions);
makeButton('Load experiment','Load the saved session and its bounded recent chart buffer. All raw recorded measurements remain exportable.',async()=>{await call('load',{id:historySelect.value});await poll()},historyActions);
makeButton('Delete experiment','Permanently delete the selected framework experiment, its measurements, and events.',async()=>{
 if(!historySelect.value)throw Error('Select an experiment');
 if(!window.confirm('Delete this experiment and all its recorded measurements permanently?'))return;
 await call('delete',{id:historySelect.value});await loadHistory();await poll();
},historyActions);
for(const format of ['csv','json','zip'])makeButton('Export '+format.toUpperCase(),'Download '+format.toUpperCase()+' for the selected saved experiment. ZIP includes raw CSV/JSON, configuration, statistics, device identities, capabilities, definitions, and the event log.',()=>{
 if(!historySelect.value)throw Error('Select an experiment');location.href='api/framework/export?id='+encodeURIComponent(historySelect.value)+'&format='+format;
},historyActions);
const storageText=el('p');historySection.append(storageText);
function renderMetricDefinitions(){
 for(const [key,m] of Object.entries(state.metrics)){
  const checkbox=input('checkbox');checkbox.dataset.metric=key;checkbox.id='metric-'+key;
  checkbox.onchange=()=>{state.config.metrics=checkbox.checked?[...new Set([...state.config.metrics,key])]:state.config.metrics.filter(k=>k!==key);scheduleSave();updateSummary();renderDashboard(true)};
  const wrap=textRow(m.label+(m.unit?' ('+m.unit+')':''),checkbox,m.explanation||'Enable this supported metric. Availability depends on device capabilities.');
  const support=el('small');support.dataset.support=key;wrap.append(support);
  forms.querySelector('[data-metric-group="'+m.group+'"]').append(wrap);
 }
}
async function loadDevices(){
 const response=await fetch('api/devices');const data=await response.json();if(!response.ok)throw Error(data.error);
 state.devices=data;deviceList.replaceChildren();
 for(const d of data){
  const n=input('checkbox');n.dataset.node=d.id;n.checked=state.config.device_ids.includes(d.id);
  const title=d.name+(d.area?' | '+d.area:'')+' | Node #'+d.id;
  const wrap=textRow(title,n,'Select this device for independent acquisition. Manufacturer: '+(d.manufacturer||'N/A')+'. Model: '+(d.product_name||'N/A')+'. Serial: '+(d.serial_number||'N/A')+'. Matter node IDs and operational instance IDs are not MAC addresses.');
  const details=el('small',(d.manufacturer||'N/A')+' | '+(d.product_name||'N/A')+' | S/N '+(d.serial_number||'N/A')+' | '+(d.thread?'Thread diagnostics':'Basic reads')+' | ICD '+(d.icd?.detected?'detected':'not discovered')+' | Address '+(d.thread_extended_address||'N/A')+' | Power '+(d.power_source||'N/A')+' | Battery '+(d.battery_percent!=null?d.battery_percent+'%':'N/A')+' | Types '+(d.device_types?.length?JSON.stringify(d.device_types):'N/A'));
  wrap.append(details);deviceList.append(wrap);
  n.onchange=()=>{state.config.device_ids=n.checked?[...new Set([...state.config.device_ids,d.id])]:state.config.device_ids.filter(id=>id!==d.id);scheduleSave();updateSummary();renderMetricSupport()};
 }
 updateSummary();
}
async function inspectCapabilities(withOtbr){
 state.caps=await call('capabilities',{otbr_url:withOtbr?state.config.otbr_url:''});renderMetricSupport();
}
function renderMetricSupport(){
 for(const n of forms.querySelectorAll('[data-support]')){
  const states=state.config.device_ids.map(id=>({id,c:state.caps?.devices[id]?.[n.dataset.support]}));
  n.textContent=states.length?states.map(({id,c})=>'#'+id+': '+(c?.status?.replaceAll('_',' ')||'not inspected')).join(' | '):'Select a device to inspect support';
 }
}
async function loadHistory(){
 state.history=await call('history');const previous=historySelect.value;historySelect.replaceChildren();
 for(const run of state.history){const o=el('option',run.name+' | '+new Date(run.started_at).toLocaleString('en-GB')+' | '+run.state+' | '+run.configuration.device_ids.map(id=>'#'+id).join(', '));o.value=run.id;historySelect.append(o)}
 const current=state.status?.run?.id;
 if([...historySelect.options].some(o=>o.value===previous))historySelect.value=previous;
 else if(current)historySelect.value=current;
}
let renderKey='',plotView={scale:1,offset:0};
function fmt(value,unit=''){
 if(value==null)return 'N/A';
 if(typeof value==='number')return (Number.isInteger(value)?String(value):Number(value.toFixed(3)).toString())+(unit?' '+unit:'');
 if(typeof value==='object')return JSON.stringify(value);
 return String(value);
}
function renderDashboard(force=false){
 if(byId('experimentPanel').hidden||state.pausedView||window.FrameworkCharts?.interacting||byId('helpDialog')?.open)return;
 for(const d of dashboard.querySelectorAll('details'))folds.set(d.dataset.sectionTitle,d.open);
 const s=state.status,c=s?.run?.configuration||state.config;
 if(!c)return;
 const key=JSON.stringify([s,c,state.caps]);
 if(!force&&key===renderKey)return;renderKey=key;
 window.FrameworkCharts?.destroyAll();
 dashboard.replaceChildren();
 const overview=section(dashboard,'Experiment Overview','Each device has independent cumulative and rolling statistics. Unsupported or absent values remain N/A. Live charts use a bounded buffer; exports contain all recorded samples.',true);
 overview.append(el('p',s?.run? s.run.name+' | '+s.run.state+' | '+fmt(s.run.elapsed_s,'s')+' | '+s.run.acquired_samples+' acquired samples':'No experiment loaded. Select devices and start an experiment.'));
 if(!s?.run)return;
 if(c.visualizations.cards){
  const cards=el('div',null,'kpi-cards');overview.append(cards);
  for(const d of s.run.devices){
   const card=el('div',null,'kpi-card');card.append(el('h3',d.name+' (#'+d.id+')'));
   for(const key of ['requests','success_rate','p95','actual_interval']){
    if(!c.metrics.includes(key))continue;
    const label=el('div',null,'metric-heading');label.append(el('span',state.metrics[key].label),info(state.metrics[key].label,state.metrics[key].explanation));
    card.append(label,el('div',fmt(s.statistics[d.id]?.cumulative[key],state.metrics[key].unit),'metric'));
   }
   cards.append(card);
  }
 }
 const selected=c.metrics,rows=s.samples||[],devices=s.run.devices,latestMeasurements=new Map();
 for(const row of rows)for(const m of row.measurements||[])latestMeasurements.set(row.node_id+'/'+m.metric_id,m);
 for(const [group,title] of Object.entries(state.groups)){
  const enabled=selected.filter(k=>state.metrics[k].group===group);if(!enabled.length)continue;
  const body=section(dashboard,title,'Only enabled metrics are shown. Cumulative statistics use the full recorded run; rolling statistics use the configured recent sample window. Source and validity are available in Device Diagnostics.',group==='radio'||group==='reliability'||group==='timing');
  if(c.visualizations.cards){
   const scroll=el('div',null,'table-scroll'),table=el('table'),head=el('thead'),tr=el('tr');tr.append(el('th','Metric'));
   for(const d of devices)tr.append(el('th',d.name+' (#'+d.id+')'));head.append(tr);table.append(head);
   const tbody=el('tbody');
   for(const key of enabled){
    const m=state.metrics[key],row=el('tr'),label=el('th',m.label);label.scope='row';label.append(info(m.label,m.explanation||'Device-reported value. No value is fabricated.'));row.append(label);
    for(const d of devices){
     const caps=s.run.capabilities[d.id]?.[key],stats=s.statistics[d.id],value=stats?.cumulative[key];
     const cell=el('td',fmt(value,m.unit));cell.title=fmt(value,m.unit);
     const measurement=latestMeasurements.get(d.id+'/'+key);
     if(measurement)cell.append(el('small',measurement.kind+' | '+measurement.source+' | Freshness: '+measurement.freshness+' | Acquired: '+new Date(measurement.acquisition_timestamp).toLocaleTimeString('en-GB')));
     if(caps?.status!=='supported'){cell.textContent='N/A';cell.append(el('small',caps?.reason||'Unavailable'))}
     if(c.visualizations.rolling&&stats?.rolling[key]!=null){cell.append(el('small','Rolling: '+fmt(stats.rolling[key],m.unit)))}
     row.append(cell);
    }
    tbody.append(row);
   }
   table.append(tbody);scroll.append(table);body.append(scroll);
  }
  if(c.visualizations.charts){
   const chartKeys=group==='radio'?enabled.filter(k=>['last_rssi','average_rssi','link_quality_in','frame_error_rate'].includes(k)):group==='timing'?enabled.filter(k=>['read_duration','actual_interval','scheduling_delay'].includes(k)):group==='reliability'?enabled.filter(k=>k==='success_rate'):[];
   for(const key of chartKeys)if(key!=='success_rate'||c.visualizations.success)chart(body,key,rows,devices,c,s.events);
  }
 }
 if(c.visualizations.histogram&&selected.some(k=>state.metrics[k].group==='timing'))distribution(overview,'Latency histogram','latency',rows,devices,false);
 if(c.visualizations.cdf&&selected.some(k=>state.metrics[k].group==='timing'))distribution(overview,'Latency cumulative distribution','latency',rows,devices,true);
 if(c.visualizations.rssi_distribution&&selected.includes('last_rssi'))distribution(overview,'RSSI distribution','rssi',rows,devices,false);
 if(c.visualizations.timeline){
  const body=section(dashboard,'Connectivity and outage timeline','Only remote request outcomes are shown. Failed runs meet the configured threshold before being classified as observed outages. Gaps do not prove availability.',true);
  window.FrameworkCharts.timeline(body,rows,devices,c.failure_threshold);
 }
 if(c.visualizations.topology&&selected.some(k=>['neighbor_table','router_table','role'].includes(k))){
  const body=section(dashboard,'Thread topology','Lines represent reported direct neighbor relationships. Unknown addresses stay unknown; no device is assumed to connect directly to the ZBT-2.',true);
  window.FrameworkCharts.topology(body,rows,devices);
 }
 const events=section(dashboard,'Experimental Events','UTC acquisition markers, changes in conditions, execution transitions, and active-window requests are stored with the experiment.');
 for(const e of (s.events||[]).slice().reverse())events.append(el('p',new Date(e.timestamp).toLocaleString('en-GB')+' | '+e.kind+' | '+e.text+(Object.keys(e.data||{}).length?' | '+JSON.stringify(e.data):'')));
 const diagnostics=section(dashboard,'Device Diagnostics','Capability status describes the cached/advertised interface, not a guarantee of valid readings. Each measurement records source, unit, validity, timestamp, and freshness. A constant RSSI is not proof of cache reuse.');
 for(const d of devices){
  const body=section(diagnostics,d.name+' (#'+d.id+')','These values describe this Matter node. Thread addresses are reported explicitly and are never inferred from internal identifiers.');
  body.append(el('pre',JSON.stringify({device:d,capabilities:s.run.capabilities[d.id],latest_measurements:rows.filter(r=>r.node_id===d.id).at(-1)?.measurements||[]},null,2)));
 }
 diagnostics.append(el('pre',JSON.stringify({matter_report_stream:s.report_stream||{status:'not collected'}},null,2)));
 const otbr=section(diagnostics,'Global Border Router diagnostics','Read-only OTBR REST snapshot. Global values are never presented as measurements of a selected sensor.');
 otbr.append(el('pre',JSON.stringify(s.otbr||{status:'not collected',reason:'Enable OTBR acquisition and configure a reachable REST origin.'},null,2)));
 for(const d of dashboard.querySelectorAll('details'))if(folds.has(d.dataset.sectionTitle))d.open=folds.get(d.dataset.sectionTitle);
}
function chart(parent,key,rows,devices,c,events){
 const title=el('h3',state.metrics[key].label);parent.append(title);help.heading(title,[state.metrics[key].label,'Time is shown at the actual occurrence, using the browser time zone. Hover or tap for exact values, wheel to zoom, and drag to pan. Missing measurements appear as gaps.']);
 window.FrameworkCharts.series(parent,{key,rows,devices,unit:state.metrics[key].unit,window:c.chart_window,view:plotView,events,rolling:c.visualizations.rolling,rollingWindow:c.rolling_window,time:c.limit_kind==='time'});
}
function distribution(parent,title,kind,rows,devices,cdf){
 const body=section(parent,title,'Computed from the current bounded chart buffer, excluding warm-up and missing values. Histogram and CDF describe observed samples, not all radio frames.');
 window.FrameworkCharts.distribution(body,{kind,rows,devices,cdf});
}
async function poll(){
 if(state.busy)return;state.busy=true;
 try{
  state.status=await call('status');
  const run=state.status.run,a=active();
  liveState.textContent=(run?.state||'Idle')+' | '+(run?Number(run.elapsed_s).toFixed(1)+' s | '+run.acquired_samples+' samples':'No experiment started')+(state.pausedView?' | Visualization paused; acquisition continues':'');
  if(run?.error)notice.textContent=run.error;
  buttons.start.disabled=a;buttons.pause.disabled=!a||run.state==='Paused';buttons.resume.disabled=run?.state!=='Paused';
  buttons.stop.disabled=!a;buttons.reset.disabled=a;buttons.save.disabled=!run;
  storageText.textContent='SQLite: '+(state.status.storage.database_bytes/1024/1024).toFixed(2)+' MiB | '+state.status.storage.recorded_samples+' recorded samples | live buffer: '+state.status.buffer_limit+' samples';
  updateSummary();renderDashboard();
 }finally{state.busy=false}
}
async function init(){
 state.document=await call('config');state.metrics=state.document.metrics;state.groups=state.document.groups;
 state.config=state.document.profiles[state.document.selected];renderMetricDefinitions();
 await loadDevices();applyConfiguration();await inspectCapabilities(false);await poll();await loadHistory();
 if(state.document.recovery_notice)notice.textContent=state.document.recovery_notice;
 setInterval(()=>perform(poll),1000);
}
byId('experimentTab').addEventListener('click',()=>requestAnimationFrame(()=>renderDashboard(true)));
window.addEventListener('pagehide',()=>{clearTimeout(state.timer);clearTimeout(state.conditionTimer)});
perform(init);
})();
