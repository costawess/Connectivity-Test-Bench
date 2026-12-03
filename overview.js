/* Overview tab of the Matter / Thread workspace. It answers two questions compactly:
   how connectivity changes with distance, and how the device's data can be accessed.
   It reads recorded results and the Matter Server cache. Device traffic happens only when you
   start a measurement; a report observation only listens to what the Matter Server forwards. */
(()=>{
'use strict';
const help=window.AppHelp,panel=document.getElementById('overviewPanel');
if(!panel)return;
const SVG='http://www.w3.org/2000/svg';
const NEEDED=['last_rssi','average_rssi','link_quality_in','requests','successful','failed','success_rate','timeout_rate','read_duration','mean_latency','p95','actual_interval'];
const GROUPS=[['application','Measurements and functions',true],['metadata','Metadata',false],['network','Network and diagnostics',false],['system','Other system clusters',false]];
const state={devices:[],analysis:null,access:null,exclude:new Set(stored('overview-exclude',[])),link:'',loading:false,wasVisible:false,last:0,request:0};

function stored(key,fallback){try{return JSON.parse(localStorage.getItem(key))??fallback}catch{return fallback}}
function store(key,value){try{localStorage.setItem(key,JSON.stringify(value))}catch{/* Storage can be blocked. */}}
function el(tag,text,className){const n=document.createElement(tag);if(text!=null)n.textContent=text;if(className)n.className=className;return n}
function svg(tag,attributes,text){const n=document.createElementNS(SVG,tag);for(const [k,v] of Object.entries(attributes))n.setAttribute(k,v);if(text!=null)n.textContent=text;return n}
async function api(path,body){
 const response=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 let data;try{data=await response.json()}catch{throw Error('The app returned an invalid response (HTTP '+response.status+')')}
 if(!response.ok)throw Error(data.error||'HTTP '+response.status);
 return data;
}
const num=v=>typeof v==='number'&&Number.isFinite(v);
function fmt(v,digits=1,unit=''){return num(v)?Number(v.toFixed(digits)).toLocaleString('en-GB',{maximumFractionDigits:digits})+(unit?' '+unit:''):'—'}
function clock(value){const s=Math.max(0,Math.round(value||0)),m=Math.floor(s/60);return (m>=60?Math.floor(m/60)+':'+String(m%60).padStart(2,'0'):m)+':'+String(s%60).padStart(2,'0')}
function when(iso){const d=new Date(iso);return Number.isFinite(d.getTime())?d.toLocaleString('en-GB',{dateStyle:'short',timeStyle:'short'}):'Unknown time'}
function count(n,word){return `${n} ${word}${n===1?'':'s'}`}
function span(seconds){return !num(seconds)?'—':seconds<120?fmt(seconds,seconds<10?2:1,'s'):seconds<7200?fmt(seconds/60,1,'min'):fmt(seconds/3600,1,'h')}
function neighborName(value){
 try{const raw=String(value),hex=/^\d+$/.test(raw)?BigInt(raw).toString(16):raw.replace(/^0x/i,'');return '0x'+hex.padStart(16,'0').toUpperCase()}
 catch{return String(value)}
}
const device=()=>deviceSelect.value;
function visible(){return panel.isConnected&&!document.hidden&&!panel.closest('[hidden]')}
async function perform(action){try{await action()}catch(error){notice.textContent=error.message}}

function heading(parent,tag,text,entry){const h=el(tag,text);parent.append(h);help.heading(h,entry);return h}
function field(label,node,...explanation){
 const wrap=el('div',null,'help-field'),head=el('div',null,'field-heading'),caption=el('label',label);
 if(!node.id)node.id='overview-'+label.toLowerCase().replace(/[^a-z]+/g,'-').replace(/-$/,'');
 caption.htmlFor=node.id;head.append(caption,help.button([label,...explanation]));wrap.append(head,node);return wrap;
}
function button(label,explanation,action,parent,primary=false){
 const b=el('button',label);b.type='button';if(primary)b.classList.add('overview-primary');
 b.addEventListener('click',()=>perform(action));parent.append(b);help.action(b,[label,...explanation]);return b;
}
function numberInput(key,value,min,max){
 const n=el('input');n.type='number';n.step='any';n.min=min;n.max=max;n.value=stored(key,value);
 n.addEventListener('change',()=>{if(n.checkValidity()&&n.value!=='')store(key,Number(n.value))});return n;
}
function table(columns,rows,className='overview-table'){
 const scroll=el('div',null,'table-scroll'),t=el('table',null,className),head=el('thead'),top=el('tr'),body=el('tbody');
 for(const c of columns){const th=el('th',c);th.scope='col';top.append(th)}
 head.append(top);
 for(const row of rows){const tr=el('tr');for(const v of row)tr.append(v instanceof Node?v:el('td',v==null?'—':String(v)));body.append(tr)}
 t.append(head,body);scroll.append(t);return scroll;
}
function cell(main,detail){const td=el('td',main);if(detail)td.append(el('small',detail));return td}

// Layout -------------------------------------------------------------------------------------

const toolbar=el('section',null,'overview-toolbar'),deviceSelect=el('select');
toolbar.append(field('Device',deviceSelect,'Both sections below describe only this Matter device. Devices with Thread diagnostics are listed first.','Changing the device does not send anything to it.'));
const toolbarActions=el('div',null,'actions');toolbar.append(toolbarActions);
button('Refresh',['Reload the device list, the recorded results, and the cached device description.','Nothing is sent to the device.'],()=>refreshAll(true),toolbarActions);
const notice=el('p',null,'overview-notice');notice.setAttribute('role','status');
panel.append(toolbar,notice);

const connectivity=el('section');panel.append(connectivity);
heading(connectivity,'h2','Connectivity',['Connectivity versus distance','Every recorded sample keeps the distance entered for it. This view groups all recorded Thread samples of the selected device by that distance: experiments from this app and older compatibility-tool runs.','RSSI and link quality (0-3) are reported by the device for frames it receives from one Thread neighbor. Choose that neighbor in Thread link. Reliability is the share of read requests that succeeded; timeouts are part of the failures.','Distance is an annotation, not a measurement. Runs started without changing it are recorded at the default distance of 1 m. Exclude a run in Runs included if its distance is wrong.']);
connectivity.append(el('p','How do RSSI, link quality and connection reliability change with distance?','overview-question'));
const form=el('div',null,'overview-form');connectivity.append(form);
const distanceInput=numberInput('overview-distance',1,0,10000),minutesInput=numberInput('overview-minutes',2,.1,1440),intervalInput=numberInput('overview-interval',1,.1,3600);
form.append(field('Distance (m)',distanceInput,'Distance between the device and your reference point, usually the Border Router. Use the same reference for every measurement.','It is saved with each sample. Changing it during a measurement (Update distance) supports walk tests.'),
 field('Duration (min)',minutesInput,'How long each measurement runs. Two minutes at one read per second gives about 120 reads.'),
 field('Interval (s)',intervalInput,'Requested time between reads. Each read also collects the neighbor table, so RSSI and link quality are sampled at the same rate.'));
const formActions=el('div',null,'actions overview-actions');form.append(formActions);
const startButton=button('Start measurement',['Start an experiment for the selected device at this distance, using the selected experiment profile with the connectivity metrics added.','The saved profile is not changed. The run appears in the Connectivity experiments tab and its history.'],startMeasurement,formActions,true);
const distanceButton=button('Update distance',['Record the new distance for the following samples of the running measurement.','Use it when moving the device during one run. The change is saved as a timestamped event.'],updateDistance,formActions);
const stopButton=button('Stop',['Stop the running experiment. Samples already recorded are kept.'],()=>control('stop'),formActions);
stopButton.classList.add('overview-stop');
const runStatus=el('p',null,'overview-status');runStatus.setAttribute('role','status');connectivity.append(runStatus);
const filters=el('div',null,'overview-filters');connectivity.append(filters);
const linkSelect=el('select');
filters.append(field('Thread link',linkSelect,'The neighbor whose RSSI and link quality are shown. The default is the neighbor with the most observations, usually the parent or the nearest router.','The address is the neighbor\'s Thread extended address, not its Matter node ID.'));
linkSelect.addEventListener('change',()=>{state.link=linkSelect.value;renderConnectivity()});
const runsBox=el('details',null,'overview-runs'),runsSummary=el('summary'),runsList=el('div',null,'overview-run-list');
runsBox.append(runsSummary,runsList);filters.append(runsBox);
const charts=el('div',null,'overview-charts'),distanceTable=el('div');
connectivity.append(charts,distanceTable);
heading(connectivity,'h3','Connectivity over time',['Connectivity over time','RSSI, link quality and read success share the same time axis, using the selected Thread link and included runs.','Each point summarizes a time interval. RSSI and link quality show the mean of fresh measurements; read success is successful reads divided by all read attempts in that interval.','Hover or focus a point for its timestamp, run, interval and sample count. Lines stop between runs and where measurements are missing.']);
const timelineNote=el('p',null,'overview-note'),timelineCharts=el('div',null,'overview-charts overview-timeline');
connectivity.append(timelineNote,timelineCharts);

const access=el('section');panel.append(access);
heading(access,'h2','Data access',['Data access','What the selected device exposes and how its data can be obtained.','Ways of access and the catalog come from the Matter Server cache. Sampling rates come from recorded reads. Reporting rates come from an observation of the reports the Matter Server forwards.']);
access.append(el('p','What measurements and metadata are available? What sampling and reporting rates are supported? Can data be streamed, requested on demand, or reported upon events?','overview-question'));
const tiles=el('div',null,'overview-tiles');access.append(tiles);
heading(access,'h3','Sampling rates (measured)',['Sampling rates (measured)','Recorded read requests for this device, grouped by the requested interval. Achieved interval is the actual time between read starts. If it is longer than requested, the device or controller cannot sustain that rate.','Read duration includes the Matter Server and controller, so it is not radio-only time.']);
const ratesBox=el('div');access.append(ratesBox);
heading(access,'h3','Reports and events (observed)',['Reports and events (observed)','Listen for the attribute changes and events the Matter Server forwards for this device. This sends nothing to the device.','The Matter Server forwards only changed values, so intervals are between value changes. A value that is reported but unchanged is not visible here. Only one observation runs at a time.']);
const observeForm=el('div',null,'overview-form');access.append(observeForm);
const observeMinutes=numberInput('overview-observe',10,.5,1440);
observeForm.append(field('Observe for (min)',observeMinutes,'How long to listen. Slow sensors can report only every few minutes, so longer observations give better rates.'));
const observeActions=el('div',null,'actions overview-actions');observeForm.append(observeActions);
const observeButton=button('Observe reports',['Start listening to the reports and events forwarded for the selected device. It does not send any request to the device.'],startObservation,observeActions,true);
const observeStop=button('Stop observation',['Stop listening. The results so far are kept.'],()=>api('api/thread/observe',{action:'stop'}).then(refreshAnalysis),observeActions);
const observeStatus=el('p',null,'overview-status');observeStatus.setAttribute('role','status');
const observedBox=el('div');access.append(observeStatus,observedBox);
heading(access,'h3','Measurements and metadata',['Measurements and metadata','Every endpoint and cluster the device exposes, with its attributes and the latest cached values. Attribute lists come from the device\'s AttributeList when it reports one.','Events are marked possible when the device does not report an EventList; they are then defined by the SDK for that cluster but not confirmed for this device.']);
const catalogBox=el('div');access.append(catalogBox);
const tooltip=el('div',null,'plot-tooltip overview-tooltip');tooltip.hidden=true;document.body.append(tooltip);

// Data loading -------------------------------------------------------------------------------

async function loadDevices(){
 const devices=await api('api/devices'),previous=device()||stored('overview-device','');
 state.devices=[...devices.filter(d=>d.thread),...devices.filter(d=>!d.thread)];
 deviceSelect.replaceChildren(...state.devices.map(d=>{const o=el('option',[d.name,d.area,'Node #'+d.id,d.thread?null:'no Thread diagnostics'].filter(Boolean).join(' · '));o.value=d.id;return o}));
 if(state.devices.some(d=>d.id===previous))deviceSelect.value=previous;
 if(!state.devices.length)notice.textContent='No Matter devices found.';
}
async function refreshAnalysis(){
 const id=device();if(!id)return;
 const request=++state.request;
 const exclude=[...state.exclude].join(',');
 const data=await api('api/thread/analysis?id='+encodeURIComponent(id)+(exclude?'&exclude='+encodeURIComponent(exclude):''));
 if(request!==state.request||id!==device())return;
 state.analysis=data;state.last=Date.now();
 renderConnectivity();renderRates();renderObservation();renderTiles();
}
async function refreshAccess(){
 const id=device();if(!id)return;
 catalogBox.replaceChildren(el('p','Loading the device description…','overview-empty'));
 try{const data=await api('api/thread/access?id='+encodeURIComponent(id));if(id!==device())return;state.access=data}
 catch(error){if(id===device()){state.access=null;catalogBox.replaceChildren(el('p',error.message,'overview-notice'))}return}
 renderCatalog();renderTiles();
}
async function refreshAll(devices){
 if(state.loading)return;state.loading=true;notice.textContent='';
 try{
  if(devices||!state.devices.length)await loadDevices();
  await Promise.all([perform(refreshAnalysis),perform(refreshAccess)]);
 }finally{state.loading=false}
}
deviceSelect.addEventListener('change',()=>{store('overview-device',device());state.link='';state.analysis=null;state.access=null;perform(()=>refreshAll(false))});

// Actions ------------------------------------------------------------------------------------

function checked(input,label){if(input.value===''||!input.checkValidity())throw Error(`${label} must be ${input.min}-${input.max}`);return Number(input.value)}
async function startMeasurement(){
 if(!device())throw Error('Select a device');
 const distance=checked(distanceInput,'Distance (m)'),minutes=checked(minutesInput,'Duration (min)'),interval=checked(intervalInput,'Interval (s)');
 const documentData=await api('api/framework/config'),profile=documentData.profiles[documentData.selected];
 const config={...profile,name:`Distance ${fmt(distance,2)} m`,description:'Started from the Connectivity & data access tab.',device_ids:[device()],
  termination:'automatic',limit_kind:'time',duration_minutes:minutes,interval,radio_interval:interval,warmup_seconds:0,
  mode:profile.mode==='idle'?'polling':profile.mode,acquisition:{...profile.acquisition,active:true,radio:true},
  metrics:[...new Set([...profile.metrics,...NEEDED])],conditions:{...profile.conditions,distance_m:distance}};
 await api('api/framework/start',{config});
 notice.textContent='';await refreshAnalysis();
}
async function updateDistance(){
 const distance=checked(distanceInput,'Distance (m)'),run=state.analysis?.run;
 if(!run?.active)throw Error('No measurement is running');
 await api('api/framework/conditions',{conditions:{...run.conditions,distance_m:distance}});
 await refreshAnalysis();
}
async function control(operation){await api('api/framework/'+operation,{});await refreshAnalysis()}
async function startObservation(){
 if(!device())throw Error('Select a device');
 await api('api/thread/observe',{id:device(),minutes:checked(observeMinutes,'Observe for (min)')});
 await refreshAnalysis();
}

// Connectivity -------------------------------------------------------------------------------

function renderConnectivity(){
 const data=state.analysis;if(!data)return;
 const run=data.run||{},mine=run.active&&run.device_ids?.includes(device());
 startButton.disabled=!device()||run.active||run.legacy_running;
 distanceButton.disabled=!mine;stopButton.disabled=!run.active;
 runStatus.textContent=run.active
  ?`${mine?'Measuring this device':'Another experiment is running: '+run.name} · ${fmt(run.distance_m,2,'m')} · ${clock(run.elapsed_s)}${run.duration_s?' of '+clock(run.duration_s):''} · ${run.state}`
  :run.legacy_running?'The compatibility tool is running a test. Stop it before starting a measurement.'
  :'No measurement running. Place the device, enter its distance, and start a measurement.';
 const links=data.neighbors;
 if(!links.some(l=>l.neighbor===state.link))state.link=links[0]?.neighbor||'';
 linkSelect.replaceChildren(...links.map((l,i)=>{const o=el('option',`${neighborName(l.neighbor)} · ${count(l.observations,'observation')}${i?'':' (most)'}`);o.value=l.neighbor;return o}));
 linkSelect.value=state.link;linkSelect.disabled=links.length<2;
 const included=data.sessions.filter(s=>s.included).length;
 runsSummary.textContent=`Runs included: ${included} of ${data.sessions.length}`;
 runsList.replaceChildren(...data.sessions.map(s=>{
  const box=el('input');box.type='checkbox';box.checked=s.included;box.id='overview-run-'+s.id;
  box.addEventListener('change',()=>{if(box.checked)state.exclude.delete(s.id);else state.exclude.add(s.id);store('overview-exclude',[...state.exclude]);perform(refreshAnalysis)});
  const label=el('label');label.htmlFor=box.id;
  label.append(box,el('span',`${when(s.started_at)} · ${s.name||'Experiment'} · ${s.distances.length?s.distances.map(d=>fmt(d,2)).join(', ')+' m':'no distance'} · ${count(s.reads,'read')}`));
  return label;
 }));
 renderTimeline(data);
 const rows=data.distances,link=state.link,measured=rows.filter(r=>r.distance_m!=null);
 const linkPoints=metric=>measured.map(r=>{const s=r.links[link]?.[metric];return s?{x:r.distance_m,y:s.mean,lo:s.mean-s.std,hi:s.mean+s.std,
  lines:[fmt(r.distance_m,2,'m'),`Mean ${fmt(s.mean,metric==='rssi'?1:2)}${metric==='rssi'?' dBm':''} · SD ${fmt(s.std,2)}`,`Range ${fmt(s.min,1)} to ${fmt(s.max,1)} · ${s.n} samples`]}:null}).filter(Boolean);
 const success=measured.filter(r=>r.reads).map(r=>({x:r.distance_m,y:r.success_rate,lines:[fmt(r.distance_m,2,'m'),`Success ${fmt(r.success_rate,1)}% of ${r.reads} reads`,`Timeouts ${fmt(r.timeout_rate,1)}%`]}));
 charts.replaceChildren(
  chart('RSSI','dBm',linkPoints('rssi'),{minSpan:6}),
  chart('Link quality','0-3',linkPoints('lqi'),{domain:[0,3]}),
  chart('Read success','%',success,{domain:[0,100]}));
 distanceTable.replaceChildren(rows.length?table(['Distance','Runs','Reads','Success','Timeouts','RSSI mean ± SD','Link quality','Read duration median / P95'],rows.map(r=>{
  const rssi=r.links[link]?.rssi,lqi=r.links[link]?.lqi;
  return [r.distance_m==null?'Not recorded':fmt(r.distance_m,2,'m'),r.sessions,r.reads,fmt(r.success_rate,1,'%'),fmt(r.timeout_rate,1,'%'),
   rssi?cell(`${fmt(rssi.mean,1)} ± ${fmt(rssi.std,1)} dBm`,count(rssi.n,'sample')):'—',lqi?cell(fmt(lqi.mean,2),count(lqi.n,'sample')):'—',
   r.latency.n?`${fmt(r.latency.median,0)} / ${fmt(r.latency.p95,0)} ms`:'—'];
 })):el('p','No recorded samples for this device yet. Start a measurement at the first distance.','overview-empty'));
}
function renderTimeline(data){
 const runs=data.timeline||[],times=runs.flatMap(r=>r.points.map(p=>p.timestamp));
 if(!times.length){
  timelineNote.textContent='';
  timelineCharts.replaceChildren(el('p','No timestamped measurements in the included runs.','overview-empty'));return;
 }
 let start=Infinity,end=-Infinity;
 for(const t of times){start=Math.min(start,t);end=Math.max(end,t)}
 const width=Math.max(...runs.filter(r=>r.points.length).map(r=>r.interval_s));
 const xDomain=[start,end===start?start+width:end],duration=xDomain[1]-start;
 const timeLabel=t=>new Date(t*1000).toLocaleString('en-GB',duration>=86400
  ?{day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'}
  :{hour:'2-digit',minute:'2-digit',...(duration<3600?{second:'2-digit'}:{})});
 const options={time:true,xDomain,xLabel:timeLabel};
 timelineNote.textContent=`${when(new Date(start*1000))} to ${when(new Date(end*1000))}. Points summarize time intervals (1 s initially, wider for long runs); hover for details.`;
 function points(metric){
  const result=[];
  for(const run of runs){
   const session=data.sessions.find(s=>run.session===s.kind+':'+s.id);
   let segment=0,previous=null;
   for(const p of run.points){
    const stats=p.links[state.link]?.[metric],value=metric==='success'?p.success_rate:stats?.mean;
    if(!num(value)){segment++;previous=null;continue}
    if(previous!==null&&p.timestamp-previous>run.interval_s*1.5)segment++;
    previous=p.timestamp;
    const lines=[new Date(p.timestamp*1000).toLocaleString('en-GB')+' - '+new Date((p.timestamp+run.interval_s)*1000).toLocaleTimeString('en-GB'),
     session?.name||run.session,`Interval: ${fmt(run.interval_s,0)} s`];
    if(metric==='success')lines.push(`Success ${fmt(value,1)}% of ${p.reads} reads`,`${p.timeouts} timeouts`);
    else lines.push(`${metric==='rssi'?'RSSI':'Link quality'} ${fmt(value,2)}${metric==='rssi'?' dBm':''}`,`${stats.n} samples; range ${fmt(stats.min,1)} to ${fmt(stats.max,1)}`);
    result.push({x:p.timestamp,y:value,series:run.session+':'+segment,lines});
   }
  }
  return result;
 }
 timelineCharts.replaceChildren(
  chart('RSSI','dBm',points('rssi'),{...options,minSpan:6}),
  chart('Link quality','0-3',points('lqi'),{...options,domain:[0,3]}),
  chart('Read success','%',points('success'),{...options,domain:[0,100]}));
}
function domain(lo,hi,count){
 const raw=(hi-lo)/count||1,magnitude=10**Math.floor(Math.log10(raw)),step=[1,2,2.5,5,10].find(s=>s*magnitude>=raw)*magnitude;
 const min=Math.floor(lo/step)*step,max=Math.ceil(hi/step)*step,ticks=[];
 for(let v=min;v<=max+step*1e-9;v+=step)ticks.push(Number(v.toFixed(10)));
 return {min,max,ticks};
}
function showTip(lines,event){
 tooltip.textContent=lines.join('\n');tooltip.hidden=false;
 const box=tooltip.getBoundingClientRect(),x=event.clientX,y=event.clientY;
 tooltip.style.left=Math.max(8,Math.min(x+14+box.width>innerWidth-8?x-box.width-14:x+14,innerWidth-box.width-8))+'px';
 tooltip.style.top=Math.max(8,Math.min(y+14+box.height>innerHeight-8?y-box.height-14:y+14,innerHeight-box.height-8))+'px';
}
const hideTip=()=>{tooltip.hidden=true};
addEventListener('scroll',hideTip,{passive:true});
/* One measure per plot; time plots share a domain and keep runs and missing data separate. */
function chart(title,unit,points,options={}){
 const figure=el('figure',null,'overview-chart'),caption=el('figcaption');
 caption.append(el('span',title,'overview-chart-title'),el('span',' ('+unit+')','overview-chart-unit'));figure.append(caption);
 if(!points.length){figure.append(el('p',options.time?'No measurements for this metric in the included runs.':'No data at a recorded distance yet.','overview-empty'));return figure}
 const W=options.time?Math.max(650,timelineCharts.clientWidth||900):300,H=180,L=options.time?56:40,R=options.time?60:12,T=10,B=34;
 const xs=points.map(p=>p.x);let x0=Math.min(...xs),x1=Math.max(...xs);
 if(options.xDomain){[x0,x1]=options.xDomain}
 else if(x0===x1){x0=Math.max(0,x0-1);x1+=1}else{const pad=(x1-x0)*.08;x0=Math.max(0,x0-pad);x1+=pad}
 let y;
 if(options.domain)y=domain(...options.domain,options.domain[1]===3?3:4);
 else{
  const lo=Math.min(...points.map(p=>p.lo??p.y)),hi=Math.max(...points.map(p=>p.hi??p.y)),extra=Math.max(0,(options.minSpan||0)-(hi-lo))/2;
  y=domain(lo-extra,hi+extra,4);
 }
 const X=v=>L+(v-x0)/(x1-x0)*(W-L-R),Y=v=>T+(1-(Math.min(y.max,Math.max(y.min,v))-y.min)/(y.max-y.min))*(H-T-B);
 const s=svg('svg',{viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':`${title} (${unit}) ${options.time?'over time. Focus a point for interval details.':'by distance. The same values are in the table below.'}`});
 for(const t of y.ticks)s.append(svg('line',{x1:L,x2:W-R,y1:Y(t),y2:Y(t),class:'grid'}),svg('text',{x:L-6,y:Y(t)+4,'text-anchor':'end',class:'axis'},fmt(t,1)));
 const distinct=[...new Set(xs)].sort((a,b)=>a-b);
 let shown=-Infinity;
 const ticks=options.time?Array.from({length:5},(_,i)=>x0+(x1-x0)*i/4):distinct.length<=8?distinct:domain(x0,x1,5).ticks.filter(t=>t>=x0&&t<=x1);
 for(const t of ticks){
  if(X(t)-shown<26)continue;  // Skip a label that would overlap the previous one.
  shown=X(t);s.append(svg('text',{x:X(t),y:H-B+16,'text-anchor':'middle',class:'axis'},options.xLabel?options.xLabel(t):fmt(t,2)));
 }
 s.append(svg('text',{x:(L+W-R)/2,y:H-3,'text-anchor':'middle',class:'axis'},options.time?'Time (local)':'Distance (m)'));
 const sorted=points.slice().sort((a,b)=>a.x-b.x);
 const series=new Map();
 for(const p of sorted){const key=p.series||'';if(!series.has(key))series.set(key,[]);series.get(key).push(p)}
 for(const group of series.values())if(group.length>1)s.append(svg('polyline',{points:group.map(p=>X(p.x)+','+Y(p.y)).join(' '),class:'series'}));
 for(const p of sorted){
  if(num(p.lo)&&num(p.hi)&&p.hi>p.lo)s.append(svg('line',{x1:X(p.x),x2:X(p.x),y1:Y(p.lo),y2:Y(p.hi),class:'whisker'}));
  s.append(svg('circle',{cx:X(p.x),cy:Y(p.y),r:4,class:'dot'}));
 }
 for(const p of sorted){
  const hit=svg('circle',{cx:X(p.x),cy:Y(p.y),r:13,class:'hit',tabindex:0,'aria-label':p.lines.join(', ')});
  hit.addEventListener('pointerenter',event=>showTip(p.lines,event));
  hit.addEventListener('pointermove',event=>showTip(p.lines,event));
  hit.addEventListener('click',event=>showTip(p.lines,event));
  hit.addEventListener('pointerleave',hideTip);
  hit.addEventListener('focus',()=>{const r=hit.getBoundingClientRect();showTip(p.lines,{clientX:r.right,clientY:r.top})});
  hit.addEventListener('blur',hideTip);
  s.append(hit);
 }
 figure.append(s);return figure;
}

// Data access --------------------------------------------------------------------------------

function tile(title,status,kind,lines,explanation){
 const box=el('div',null,'overview-tile'),head=el('div',null,'overview-tile-head');
 head.append(el('h3',title),help.button([title,...explanation]));
 const badge=el('p',null,'overview-badge '+kind);badge.append(el('span',{yes:'✓',no:'✕',maybe:'?',note:'!'}[kind],'overview-icon'),' '+status);
 box.append(head,badge,...lines.filter(Boolean).map(line=>el('p',line,'overview-tile-line')));
 return box;
}
function renderTiles(){
 const a=state.analysis,c=state.access;if(!a&&!c)return;
 const intervals=a?.rates.intervals||[],reads=intervals.reduce((n,i)=>n+i.reads,0);
 const overall=intervals.find(i=>i.reads===Math.max(...intervals.map(j=>j.reads)));
 const obs=a?.observation,changes=(obs?.attributes||[]).reduce((n,i)=>n+i.count,0),observedEvents=(obs?.events||[]).reduce((n,i)=>n+i.count,0);
 const counts=c?.counts,icd=c?.icd,thread=c?.thread;
 const eventNames=(c?.clusters||[]).filter(x=>x.event_source==='advertised').flatMap(x=>x.events.map(e=>x.name+'.'+e.name));
 tiles.replaceChildren(
  tile('On demand','Supported','yes',[
   reads?`${count(reads,'read')} recorded · ${fmt(intervals.reduce((n,i)=>n+i.success_rate*i.reads,0)/reads,1)}% successful`:'No reads recorded for this device yet.',
   overall?.latency_median_ms!=null?`Typical read ${fmt(overall.latency_median_ms,0)} ms (P95 ${fmt(overall.latency_p95_ms,0)} ms)`:null,
   'Any attribute can be read on request.'],
   ['On-demand reads','The controller can read any attribute whenever it wants. This is how experiments sample the device.','A sleepy device answers only when it is awake, so a read can wait for its next poll or time out.']),
  tile('Streaming','Supported (subscription)','yes',[
   'The Matter Server keeps a subscription and forwards changed values.',
   obs?.started_at?`Observed ${count(changes,'change')} on ${count(obs.attributes.length,'attribute')} in ${span(obs.listening_s)}`:'Not observed yet. Use Observe reports below.'],
   ['Streaming with subscriptions','Matter devices push attribute reports through subscriptions; Home Assistant\'s Matter Server keeps one for each device.','The device decides when to send within the negotiated minimum and maximum intervals, and also reports changes.']),
  tile('Events',counts?.events?`${count(counts.events,'event type')} advertised`:counts?.sdk_events?'Possible, not advertised':'None found',counts?.events?'yes':counts?.sdk_events?'maybe':'no',[
   eventNames.length?eventNames.slice(0,4).join(', ')+(eventNames.length>4?` and ${eventNames.length-4} more`:''):counts?.sdk_events?`The device does not report an EventList; the SDK defines ${counts.sdk_events} events for its clusters.`:null,
   obs?.started_at?`${count(observedEvents,'event')} observed`:null],
   ['Events','Matter events are timestamped records such as a startup, a button press, or an alarm. They are delivered through the same subscription as attribute reports.','Advertised means the device lists the event in EventList. Possible means it is defined for the cluster but the device does not confirm it.']),
  tile('Sleep',icd?.detected?'Intermittently connected (ICD)':thread?.role===2?'Sleepy end device':[3,4,5,6].includes(thread?.role)?'Always reachable':'Unknown',icd?.detected||thread?.role===2?'note':[3,4,5,6].includes(thread?.role)?'yes':'maybe',[
   thread?.role_name?`Thread role: ${thread.role_name}${thread.channel!=null?' · channel '+thread.channel:''}`:null,
   icd?.detected?`Idle up to ${fmt(icd.idle_s,0)} s · active ${fmt(icd.active_ms,0)} ms${icd.operating_mode?' · '+icd.operating_mode:''}`:null,
   icd?.detected?`Check-in protocol: ${icd.check_in==null?'unknown':icd.check_in?'yes':'no'}`:null],
   ['Sleep and reachability','Routers and end devices with the receiver on can be read at any time. Sleepy devices wake periodically, which limits how fast they can be read and how soon reports arrive.','ICD idle duration is the longest time the device may stay unreachable; active duration is how long it stays awake after activity.'])
 );
}
function renderRates(){
 const rates=state.analysis?.rates;if(!rates)return;
 ratesBox.replaceChildren(rates.intervals.length?table(['Requested interval','Achieved median (P95)','Reads','Success','Read duration median (P95)'],rates.intervals.map(i=>[
  i.requested_s==null?'Unknown':fmt(i.requested_s,2,'s'),`${fmt(i.achieved_median_s,2)} (${fmt(i.achieved_p95_s,2)}) s`,i.reads,fmt(i.success_rate,1,'%'),
  `${fmt(i.latency_median_ms,0)} (${fmt(i.latency_p95_ms,0)}) ms`])):el('p','No recorded reads yet. Measurements at different intervals show which sampling rates the device sustains.','overview-empty'),
  el('p',rates.diagnostic_samples?`RSSI and link quality were sampled ${count(rates.diagnostic_samples,'time')}${num(rates.diagnostic_interval_median_s)?`, typically every ${fmt(rates.diagnostic_interval_median_s,2)} s`:''}.`:'','overview-note'));
}
function renderObservation(){
 const obs=state.analysis?.observation;if(!obs)return;
 observeButton.disabled=!device()||!!obs.busy_node;observeStop.disabled=!obs.busy_node;
 observeStatus.textContent=obs.active?`Listening… ${clock(obs.elapsed_s)} of ${clock(obs.duration_s)} · ${obs.state==='connected'?'connected':obs.state+(obs.reason?': '+obs.reason:'')}`
  :obs.busy_node?`An observation is running for node #${obs.busy_node}. Stop it to observe this device.`
  :obs.started_at?`Last observation: ${when(obs.started_at)} · listened ${span(obs.listening_s)} · ${obs.end_reason||'ended'}`
  :'No observation yet for this device.';
 const items=[...(obs.attributes||[]).map(i=>['Attribute',i]),...(obs.events||[]).map(i=>['Event',i])];
 observedBox.replaceChildren(items.length?table(['Attribute or event','Changes','Median interval','Shortest','Per hour','Last value'],items.map(([kind,i])=>[
  cell(i.name,kind),i.count,span(i.median_interval_s),span(i.min_interval_s),fmt(i.per_hour,1),cell(i.value??'—')])):
  el('p',obs.started_at?'Nothing was forwarded during the observation.':'','overview-empty'));
}
function renderCatalog(){
 const c=state.access;if(!c)return;
 const n=c.counts;
 catalogBox.replaceChildren(el('p',`${count(n.endpoints,'endpoint')} · ${count(n.clusters,'cluster')} · ${count(n.attributes,'attribute')} · ${count(n.events,'advertised event type')}${c.available===false?' · device currently unavailable':''}`,'overview-note'));
 for(const [group,title,open] of GROUPS){
  const clusters=c.clusters.filter(x=>x.group===group);if(!clusters.length)continue;
  const details=el('details',null,'overview-group'),summary=el('summary',`${title} (${clusters.length})`);
  details.open=open;details.append(summary);
  details.append(table(['Endpoint','Cluster','Attributes and cached values','Events'],clusters.map(x=>{
   const list=el('ul',null,'overview-attributes');
   for(const a of x.attributes){
    const item=el('li');item.append(el('span',a.name,'overview-attribute-name'),' ',el('span',a.readable?`${a.readable} (${a.value})`:a.cached?a.value??'null':'not cached','overview-attribute-value'));
    list.append(item);
   }
   const attributes=el('td');attributes.append(list.childElementCount?list:el('small','None listed'));
   return [String(x.endpoint),cell(x.name,`0x${x.cluster_id.toString(16).toUpperCase().padStart(4,'0')}${x.attribute_source==='cache'?' · no AttributeList':''}`),attributes,
    x.events.length?cell(x.events.map(e=>e.name).join(', '),x.event_source==='advertised'?'Advertised':'Possible (SDK)'):'—'];
  }),'overview-table overview-catalog'));
  catalogBox.append(details);
 }
}

// Refresh while visible ----------------------------------------------------------------------

function tick(){
 const now=visible();
 if(now&&!state.wasVisible)perform(()=>refreshAll(false));
 else if(now&&!state.loading&&(state.analysis?.run?.active||state.analysis?.observation?.active||state.analysis?.observation?.busy_node)&&Date.now()-state.last>3000)perform(refreshAnalysis);
 state.wasVisible=now;
}
setInterval(tick,1500);
tick();
})();
