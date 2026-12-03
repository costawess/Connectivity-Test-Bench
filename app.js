
const $=id=>document.getElementById(id);let samples=[];let nodes=[];let isRunning=false;let busy=false;let sessionIds='';let experimentInfo={};let activeTab='overview';const TABS=['overview','networkMap','battery','experiment','commands','commissioning'];let commandBusy=false,commandLoading=false,commandCatalog=null,commandCatalogNode=null,catalogRequest=0;
async function api(path,body){let r=await fetch('api/'+path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});let j=await r.json();if(!r.ok)throw Error(j.error||r.status);return j}
function options(el,items){let old=el.value;el.replaceChildren();for(let [v,t] of items){let o=document.createElement('option');o.value=v;o.textContent=t;el.append(o)}if([...el.options].some(o=>o.value===old))el.value=old}
async function action(fn){try{$('message').textContent='';await fn()}catch(e){$('message').textContent=e.message}}

function deviceOption(node){
 let parts=[node.name];
 if(node.area)parts.push(node.area);
 parts.push('Node #'+node.id);
 if(node.serial_number)parts.push('S/N '+node.serial_number);
 else if(node.unique_id)parts.push('UID '+node.unique_id);
 parts.push(node.thread?'Thread diagnostics':'Basic read only');
 if(node.available===false)parts.push('Unavailable');
 return parts.join(' | ');
}
function showDevice(){
 let node=nodes.find(n=>n.id===$('device').value);
 let details=$('deviceDetails');details.replaceChildren();
 $('deviceInfo').hidden=!node;
 if(!node){$('device').title='';return}
 $('device').title=deviceOption(node);
 const fields=[
  ['Home Assistant name',node.ha_status==='matched'?node.name:null],
  ['Area',node.area],['Matter node','#'+node.id],
  ['Manufacturer',node.manufacturer],['Model / product',node.product_name],
  ['Matter node label',node.node_label],['Serial number',node.serial_number],
  ['Unique ID',node.unique_id],['Operational instance ID',node.operational_id],
  ['Vendor ID',node.vendor_id],['Product ID',node.product_id],
  ['Firmware',node.software_version],['Hardware',node.hardware_version],
  ['Availability',node.available===true?'Available':node.available===false?'Unavailable':'Unknown'],
  ['Read attribute (endpoint/cluster/attribute)',node.path]
 ];
 for(let [label,value] of fields){
  let group=document.createElement('div'),dt=document.createElement('dt'),dd=document.createElement('dd');
  dt.textContent=label;window.AppHelp?.deviceDetail(dt,label);dd.textContent=value===null||value===undefined||value===''?'Not provided':String(value);
  group.append(dt,dd);details.append(group);
 }
 let note=node.ha_error||(node.ha_status==='unmatched'?'No Home Assistant device matches this Matter fabric and node.':'');
 $('deviceNote').textContent=note||'Names and areas come from Home Assistant. Other details come from the Matter cache; missing fields were not provided by the device.';
 let link=$('haDevice'),haBase=window.homeAssistantUrl;link.hidden=!node.ha_device_id||haBase===null;
 if(!link.hidden)link.href=(haBase||'')+'/config/devices/device/'+encodeURIComponent(node.ha_device_id);
 else link.removeAttribute('href');
}

async function refresh(){
 const previous=$('commandDevice').value;
 nodes=await api('devices');
 options($('device'),nodes.map(node=>[node.id,deviceOption(node)]));
 options($('commandDevice'),nodes.map(node=>[node.id,deviceOption(node)]));
 showDevice();showICD();
 if(!nodes.length)$('message').textContent='No readable Matter devices found.';
 if(previous!==$('commandDevice').value){commandCatalog=null;commandCatalogNode=null}
 if(activeTab==='commands')await loadCommandCatalog(false);
}
$('refresh').onclick=()=>action(refresh);
$('start').onclick=()=>action(async()=>{
 if(!$('device').value)throw Error('Select a device');
 const limit_kind=$('limitKind').value;
 const body={id:$('device').value,...Object.fromEntries(['distance','environment','interval','timeout'].map(k=>[k,$(k).value])),
  limit_kind,mode:$('mode').value,duration_ms:Number($('duration').value)*1000,renew:$('renew').checked};
 if(limit_kind==='time')body.duration_minutes=$('durationMinutes').value;else body.count=$('count').value;
 await api('start',body);await tick();
 if(experimentInfo.id)$('sessions').value=experimentInfo.id;
});
$('stop').onclick=()=>action(async()=>{await api('stop',{});await tick()});
$('export').onclick=()=>{if($('sessions').value)location.href='api/export?session='+encodeURIComponent($('sessions').value)};
function showICD(info){let node=nodes.find(n=>n.id===$('device').value);let i=info||node?.icd||{};$('icd').textContent=`ICD: ${i.detected?'detected':'not discovered'} | StayActiveRequest: ${i.supported===true?'advertised':i.supported===false?'not advertised':'unknown'} | Endpoint: ${i.endpoint??'—'} | Idle: ${i.idle_s??'—'} s | Active: ${i.active_s??'—'} s | Threshold: ${i.threshold_ms??'—'} ms | Routing role: ${node?.routing_role??'—'} | Source: ${i.source||'cached discovery'}${i.verification_error?' | '+i.verification_error:''}`}
function controls(){
 const ext=$('mode').value==='extended',timed=$('limitKind').value==='time';
 for(const id of ['device','mode','refresh','check','interval','timeout','distance','environment','limitKind'])$(id).disabled=isRunning||commandBusy;
 $('durationMinutes').disabled=isRunning||!timed;$('count').disabled=isRunning||timed;
 $('timeLimitField').hidden=!timed;$('readLimitField').hidden=timed;
 $('limitHelp').textContent=timed?'The experiment stops when the selected duration is reached. The number of reads depends on the interval and how long each read takes.':'The experiment stops after completing the selected number of reads, including failed attempts.';
 for(const id of ['duration','renew'])$(id).disabled=isRunning||!ext;
 $('start').disabled=isRunning||commandBusy||$('mode').value==='idle'||!nodes.length;
 $('stop').disabled=!isRunning;
 $('deleteSession').disabled=!$('sessions').value;$('export').disabled=!$('sessions').value;$('sleepExport').disabled=!$('sessions').value;
 commandControls();
}
$('device').onchange=()=>{showDevice();showICD()};$('mode').onchange=controls;$('check').onclick=()=>action(async()=>showICD(await api('compatibility?id='+encodeURIComponent($('device').value))));$('sleepExport').onclick=()=>{location.href='api/sleep_export?session='+encodeURIComponent($('sessions').value)};controls();
const charts=new Map();let plotHover=null;
const chartSettings={
 rssi:{label:'Last RSSI',unit:'dBm',color:'--app-chart-rssi',emptyRange:[-120,0],minSpan:2},
 lqi:{label:'Thread link quality',unit:'0-3',color:'--app-chart-lqi',emptyRange:[0,3],minSpan:2,nonnegative:true},
 rtt:{label:'Read duration',unit:'ms',color:'--app-chart-duration',emptyRange:[0,100],minSpan:0.2,nonnegative:true}
};
function plotRange(values,settings){
 const finite=values.filter(Number.isFinite);
 if(!finite.length)return {min:settings.emptyRange[0],max:settings.emptyRange[1],step:(settings.emptyRange[1]-settings.emptyRange[0])/4};
 let min=Infinity,max=-Infinity;for(const value of finite){min=Math.min(min,value);max=Math.max(max,value)}
 const span=max-min;
 const padding=span>0?span*0.12:Math.max(Math.abs(min)*0.02,settings.minSpan/2);
 min-=padding;max+=padding;
 const rawStep=(max-min)/4,magnitude=10**Math.floor(Math.log10(rawStep));
 const step=[1,2,2.5,5,10].find(n=>n>=rawStep/magnitude)*magnitude;
 min=Math.floor(min/step)*step;max=Math.ceil(max/step)*step;
 if(settings.nonnegative)min=Math.max(0,min);
 return {min,max,step};
}
function axisNumber(value,step){
 const decimals=Math.min(10,Math.max(2,Math.ceil(-Math.log10(step))+1));
 return String(Number(value.toFixed(decimals)));
}
function pointX(chart,index){
 return chart.xMax===chart.xMin?(chart.left+chart.right)/2:chart.left+(chart.right-chart.left)*(chart.xValues[index]-chart.xMin)/(chart.xMax-chart.xMin);
}
function nearestReading(chart,px){
 const target=chart.xMin+(px-chart.left)/(chart.right-chart.left)*(chart.xMax-chart.xMin);
 let left=0,right=chart.xValues.length-1;
 while(left<right){const middle=Math.floor((left+right)/2);if(chart.xValues[middle]<target)left=middle+1;else right=middle}
 return left>0&&Math.abs(chart.xValues[left-1]-target)<Math.abs(chart.xValues[left]-target)?left-1:left;
}
function xTicks(chart){
 if(!chart.rows.length)return [];
 if(!chart.timeAxis){
  return [...new Set([0,Math.floor((chart.rows.length-1)/2),chart.rows.length-1])].map(index=>({value:chart.xValues[index],label:String(chart.rows[index].sequence)}));
 }
 const span=chart.xMax-chart.xMin,capacity=Math.max(2,Math.min(8,Math.floor((chart.right-chart.left)/110)));
 const steps=[100,200,500,1000,2000,5000,10000,15000,30000,60000,120000,300000,600000,900000,1800000,3600000,7200000,21600000,43200000,86400000];
 const step=steps.find(value=>value>=span/capacity)||86400000;
 const format={hour:'2-digit',minute:'2-digit',hour12:false,...(step<60000?{second:'2-digit'}:{}),...(step<1000?{fractionalSecondDigits:3}:{})};
 const ticks=[];
 for(let value=Math.ceil(chart.xMin/step)*step;value<=chart.xMax&&ticks.length<10;value+=step){
  ticks.push({value,label:new Date(value).toLocaleTimeString('en-GB',format)});
 }
 if(ticks.length<2){
  return [...new Set([chart.xMin,chart.xMax])].map(value=>({value,label:new Date(value).toLocaleTimeString('en-GB',format)}));
 }
 return ticks;
}
function pointY(chart,value){return chart.bottom-(chart.bottom-chart.top)*(value-chart.min)/(chart.max-chart.min)}
function paintChart(chart){
 const {canvas:c,width:w,height:h,settings,min,max,step}=chart;
 const d=window.devicePixelRatio||1;
 c.width=Math.round(w*d);c.height=Math.round(h*d);
 const palette=getComputedStyle(document.documentElement);
 const color=palette.getPropertyValue(settings.color).trim();
 const secondary=palette.getPropertyValue('--app-secondary').trim();
 const primaryText=palette.getPropertyValue('--app-text').trim();
 const grid=palette.getPropertyValue('--app-border').trim();
 const x=c.getContext('2d');x.scale(d,d);x.font='12px '+getComputedStyle(document.body).fontFamily;
 const ticks=[];
 for(let i=0;i<20;i++){let value=min+i*step;if(value>max+step*1e-6)break;ticks.push(value)}
 chart.left=Math.max(52,...ticks.map(v=>x.measureText(axisNumber(v,step)).width+14));
 chart.right=Math.max(chart.left+1,w-16);chart.top=16;chart.bottom=h-42;
 x.textAlign='right';
 for(const value of ticks){
  const y=pointY(chart,value);
  x.strokeStyle=grid;x.beginPath();x.moveTo(chart.left,y);x.lineTo(chart.right,y);x.stroke();
  x.fillStyle=secondary;x.fillText(axisNumber(value,step),chart.left-10,y+4);
 }
 let prev=null,hasValue=false;
 chart.values.forEach((value,index)=>{
  if(!Number.isFinite(value)){prev=null;return}
  hasValue=true;
  const px=pointX(chart,index),py=pointY(chart,value);
  x.strokeStyle=color;x.fillStyle=color;
  if(prev){x.beginPath();x.moveTo(...prev);x.lineTo(px,py);x.stroke()}
  x.beginPath();x.arc(px,py,2.5,0,Math.PI*2);x.fill();prev=[px,py];
 });
 x.fillStyle=secondary;x.textAlign='center';
 if(!hasValue)x.fillText('No measurements available',(chart.left+chart.right)/2,(chart.top+chart.bottom)/2);
 const ticksX=xTicks(chart);
 for(const tick of ticksX){
  const px=chart.xMax===chart.xMin?(chart.left+chart.right)/2:chart.left+(chart.right-chart.left)*(tick.value-chart.xMin)/(chart.xMax-chart.xMin);
  x.textAlign=px<chart.left+30?'left':px>chart.right-30?'right':'center';
  x.fillText(tick.label,px,chart.bottom+17);
 }
 x.textAlign='center';x.fillText(chart.axisCaption,(chart.left+chart.right)/2,h-5);
 if(plotHover?.id===c.id){
  const index=chart.rows.findIndex(row=>row.sequence===plotHover.sequence);
  if(index>=0){
   const px=pointX(chart,index);x.strokeStyle=primaryText;x.setLineDash([4,4]);
   x.beginPath();x.moveTo(px,chart.top);x.lineTo(px,chart.bottom);x.stroke();x.setLineDash([]);
   if(Number.isFinite(chart.values[index])){
    x.beginPath();x.arc(px,pointY(chart,chart.values[index]),5,0,Math.PI*2);
    x.fillStyle=color;x.fill();x.strokeStyle=primaryText;x.stroke();
   }
  }
 }
 c.setAttribute('aria-label',settings.label+' ('+settings.unit+'), automatic vertical scale '+axisNumber(min,step)+' to '+axisNumber(max,step)+'. Hover, tap, or use the arrow keys to inspect readings.');
}
function clearPlotHover(){
 const old=plotHover;plotHover=null;$('plotTooltip').hidden=true;
 if(old&&charts.has(old.id))paintChart(charts.get(old.id));
}
function showPlotTooltip(){
 const tooltip=$('plotTooltip'),chart=charts.get(plotHover?.id);
 if(!chart){clearPlotHover();return}
 const index=chart.rows.findIndex(row=>row.sequence===plotHover.sequence);
 if(index<0){clearPlotHover();return}
 const row=chart.rows[index],value=chart.values[index];
 const lines=[chart.settings.label+': '+(Number.isFinite(value)?String(value)+' '+chart.settings.unit:'No measurement'),'Read #'+row.sequence+' | Matter node #'+(row.node_id??'?'),'UTC timestamp: '+(row.timestamp??'Not provided')];
 if(chart.neighbor)lines.push('Neighbor: '+neighborName(chart.neighbor));
 if(!row.ok)lines.push('Read failed'+(row.error?': '+row.error:''));
 else if(!Number.isFinite(value))lines.push('No measurement for this neighbor');
 tooltip.textContent=lines.join('\n');tooltip.hidden=false;
 const rect=chart.canvas.getBoundingClientRect();
 const anchorX=plotHover.clientX??rect.left+pointX(chart,index);
 const anchorY=plotHover.clientY??rect.top+chart.top;
 const box=tooltip.getBoundingClientRect();
 const left=anchorX+14+box.width>window.innerWidth-8?anchorX-box.width-14:anchorX+14;
 const top=anchorY+14+box.height>window.innerHeight-8?anchorY-box.height-14:anchorY+14;
 tooltip.style.left=Math.max(8,Math.min(left,window.innerWidth-box.width-8))+'px';
 tooltip.style.top=Math.max(8,Math.min(top,window.innerHeight-box.height-8))+'px';
}
function selectPlotReading(id,index,position={}){
 const chart=charts.get(id);if(!chart?.rows[index])return;
 const previous=plotHover?.id;
 plotHover={id,sequence:chart.rows[index].sequence,...position};
 if(previous&&previous!==id)paintChart(charts.get(previous));
 paintChart(chart);showPlotTooltip();
}
for(const id of Object.keys(chartSettings)){
 const canvas=$(id);canvas.tabIndex=0;
 canvas.addEventListener('pointermove',event=>{
  const chart=charts.get(id);if(!chart?.rows.length)return;
  const rect=canvas.getBoundingClientRect(),px=(event.clientX-rect.left)*chart.width/rect.width,py=(event.clientY-rect.top)*chart.height/rect.height;
  if(px<chart.left-8||px>chart.right+8||py<chart.top-8||py>chart.bottom+8){clearPlotHover();return}
  const index=nearestReading(chart,px);
  selectPlotReading(id,index,{clientX:event.clientX,clientY:event.clientY});
 });
 canvas.addEventListener('pointerdown',event=>{
  if(event.pointerType==='touch')canvas.dispatchEvent(new PointerEvent('pointermove',{clientX:event.clientX,clientY:event.clientY}));
 });
 canvas.addEventListener('pointerleave',event=>{if(event.pointerType!=='touch')clearPlotHover()});
 canvas.addEventListener('blur',clearPlotHover);
 canvas.addEventListener('keydown',event=>{
  if(event.key==='Escape'){clearPlotHover();return}
  if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
  const chart=charts.get(id);if(!chart?.rows.length)return;event.preventDefault();
  let index=plotHover?.id===id?chart.rows.findIndex(row=>row.sequence===plotHover.sequence):-1;
  if(event.key==='Home')index=0;
  else if(event.key==='End')index=chart.rows.length-1;
  else if(index<0)index=event.key==='ArrowLeft'?chart.rows.length-1:0;
  else index=Math.max(0,Math.min(chart.rows.length-1,index+(event.key==='ArrowLeft'?-1:1)));
  selectPlotReading(id,index);
 });
}
document.addEventListener('pointerdown',event=>{if(!charts.has(event.target.id))clearPlotHover()});
window.addEventListener('scroll',clearPlotHover,{passive:true});
window.addEventListener('resize',()=>{clearPlotHover();draw()});
function plot(id,values,rows,neighbor=null){
 const canvas=$(id),settings=chartSettings[id];
 const timeMode=(rows[0]?.limit_kind||experimentInfo.limit_kind||$('limitKind').value)==='time';
 const times=rows.map(row=>Date.parse(row.timestamp));
 const timeAxis=timeMode&&times.every(Number.isFinite);
 const xValues=timeAxis?times:rows.map(row=>row.sequence);
 let xMin=xValues.length?xValues[0]:0,xMax=xValues.length?xValues[xValues.length-1]:1;
 const dateLabel=rows.length?new Date(rows[0].timestamp).toLocaleDateString('en-GB'):'';
 const chart={canvas,settings,values,rows,neighbor,timeAxis,xValues,xMin,xMax,
  axisCaption:timeAxis?'Local read time'+(dateLabel?' · '+dateLabel:''):'Read sequence',
  width:canvas.clientWidth,height:220,...plotRange(values,settings)};
 charts.set(id,chart);paintChart(chart);
}
function draw(){
 if($('experimentPanel').hidden)return;
 const id=$('neighbor').value,rows=samples;
 const get=(row,key)=>row.ok?row.neighbors.find(n=>n.neighbor===id)?.[key]??null:null;
 plot('rssi',rows.map(row=>get(row,'last_rssi')),rows,id);
 plot('lqi',rows.map(row=>get(row,'lqi')),rows,id);
 plot('rtt',rows.map(row=>row.ok?row.elapsed_ms:null),rows);
 if(plotHover)showPlotTooltip();
}

$('deleteSession').onclick=()=>action(async()=>{
 if(!$('sessions').value)throw Error('Select a saved run');
 if(!window.confirm('Delete this saved run and all its measurements permanently?'))return;
 await api('delete_session',{session:$('sessions').value});sessionIds='';await tick();
});
window.AppHelp?.action($('deleteSession'),['Delete saved run','Permanently remove the selected compatibility-tool experiment, its samples, sleep events, and metadata. Stop an active run before deleting it.']);
$('neighbor').onchange=()=>{clearPlotHover();draw()};function localDate(value){
 const date=new Date(value);
 return Number.isFinite(date.getTime())?date.toLocaleString('en-GB'): 'Date unavailable';
}
function durationText(value){
 const seconds=Math.max(0,Math.ceil(value||0)),minutes=Math.floor(seconds/60);
 return (minutes>=60?Math.floor(minutes/60)+':'+String(minutes%60).padStart(2,'0'):String(minutes))+':'+String(seconds%60).padStart(2,'0');
}
function neighborName(value){
 try{
  const raw=String(value),hex=/^\d+$/.test(raw)?BigInt(raw).toString(16):raw.replace(/^0x/i,'');
  return '0x'+hex.padStart(16,'0').toUpperCase();
 }catch{return String(value)}
}
function sessionLabel(run){
 const device=run.node_name||('Device #'+(run.node_id??'?'));
 return localDate(run.started_at)+' · '+device+' · '+(run.reads||0)+' reads';
}
async function tick(){
 if(busy)return;busy=true;
 try{
  const status=await api('status');samples=status.samples;experimentInfo=status.experiment||{};
  $('running').textContent=status.running?'Running':'Stopped';isRunning=status.running||status.framework_active===true;
  const event=status.sleep?.last_event;
  $('promised').textContent=event?.promised_ms!=null?(event.promised_ms/1000)+' s':'—';
  $('remaining').textContent=status.sleep?.mode==='extended'?(status.sleep.remaining_ms/1000).toFixed(1)+' s':'—';
  $('sleepError').textContent=event?.error||'';
  $('total').textContent=samples.length;
  const successful=samples.filter(row=>row.ok);
  $('success').textContent=samples.length?(100*successful.length/samples.length).toFixed(1)+'%':'—';
  $('latency').textContent=successful.length?successful.at(-1).elapsed_ms+' ms':'—';
  $('experimentElapsed').textContent=experimentInfo.elapsed_s!=null?durationText(experimentInfo.elapsed_s):'—';
  $('remainingMetric').hidden=experimentInfo.limit_kind==='reads';
  $('experimentRemaining').textContent=experimentInfo.remaining_s!=null?durationText(experimentInfo.remaining_s):'—';
  const reasons={time_complete:'Duration reached',reads_complete:'Read target reached',stopped:'Stopped by user',error:'Ended with error'};
  $('experimentProgress').textContent=experimentInfo.started_at?
   (experimentInfo.limit_kind==='time'?'Duration: '+experimentInfo.duration_minutes+' min':'Target: '+experimentInfo.target_reads+' reads')+
   ' · Started: '+localDate(experimentInfo.started_at)+(status.running?' · Running':' · '+(reasons[experimentInfo.end_reason]||'Stopped')):'';
  const neighbors=[...new Set(samples.flatMap(row=>row.neighbors.map(n=>n.neighbor)))];
  options($('neighbor'),neighbors.map((value,index)=>[value,'Neighbor '+(index+1)+' · '+neighborName(value)]));
  $('rows').replaceChildren();
  for(const neighbor of successful.at(-1)?.neighbors||[]){
   const tr=document.createElement('tr');
   for(const key of ['neighbor','last_rssi','average_rssi','lqi','age_s']){
    const td=document.createElement('td');td.textContent=key==='neighbor'?neighborName(neighbor[key]):neighbor[key]??'—';tr.append(td);
   }
   $('rows').append(tr);
  }
  $('error').textContent=status.error||samples.at(-1)?.error||'';
  draw();
  const runs=await api('sessions');
  if(JSON.stringify(runs)!==sessionIds){
   sessionIds=JSON.stringify(runs);
   options($('sessions'),runs.map(run=>[run.id,sessionLabel(run)]));
  }
  controls();
 }catch(error){$('message').textContent=error.message}
 finally{busy=false}
}
function watchHomeAssistantTheme(){
 // Ingress can share an origin with HA. Use its theme when accessible;
 // standalone and isolated frames keep the dark defaults from the screenshot.
 try{
  if(window.parent===window)return;
  const parentDocument=window.parent.document;
  const host=parentDocument.querySelector('home-assistant');
  if(!host)return;
  const root=document.documentElement;
  const properties=['--primary-background-color','--card-background-color','--input-fill-color',
   '--primary-text-color','--secondary-text-color','--primary-color','--divider-color',
   '--ha-card-border-color','--ha-card-border-radius','--warning-color','--error-color','--success-color'];
  const sync=()=>{
   const style=window.parent.getComputedStyle(host);let changed=false;
   for(const name of properties){
    const value=style.getPropertyValue(name).trim();
    if(root.style.getPropertyValue(name)!==value){
     if(value)root.style.setProperty(name,value);else root.style.removeProperty(name);
     changed=true;
    }
   }
   if(['light','dark'].includes(style.colorScheme))root.style.colorScheme=style.colorScheme;
   if(changed)draw();
  };
  sync();
  const observer=new MutationObserver(sync);
  for(const element of [host,parentDocument.documentElement,parentDocument.body]){
   if(element)observer.observe(element,{attributes:true,attributeFilter:['style','class']});
  }
  window.addEventListener('pagehide',()=>observer.disconnect(),{once:true});
 }catch{/* The app also works when the host theme is isolated by the browser. */}
}
watchHomeAssistantTheme();

function switchTab(name,focus=false){
 activeTab=name;
 for(const tab of TABS){
  const selected=tab===name;$(tab+'Panel').hidden=!selected;
  $(tab+'Tab').setAttribute('aria-selected',String(selected));$(tab+'Tab').tabIndex=selected?0:-1;
  if(focus&&selected)$(tab+'Tab').focus();
 }
 clearPlotHover();
 if(name==='experiment')requestAnimationFrame(draw);
 else if(name==='commands'&&commandCatalogNode!==$('commandDevice').value)loadCommandCatalog(false);
}
function commandControls(){
 const locked=commandBusy||commandLoading;
 for(const id of ['commandDevice','commandCluster','commandName','loadCommands','payloadMode','commandTimeout','commandTimed','manualCommandName'])$(id).disabled=locked;
 $('verifyCommands').disabled=locked||isRunning||!$('commandDevice').value;
 const command=currentCommand();
 $('sendCommand').disabled=locked||isRunning||!command;
 $('previewCommand').disabled=locked||!command;
 $('commandExperimentNote').textContent=isRunning?'Stop the experiment before sending commands or refreshing the device catalog, to keep that traffic separate from the measurements.':'';
 if(command&&!command.schema)$('payloadMode').disabled=true;
}
function currentCluster(){
 return commandCatalog?.clusters.find(cluster=>cluster.endpoint+'/'+cluster.cluster_id===$('commandCluster').value);
}
function currentCommand(){
 return currentCluster()?.commands.find(command=>String(command.id)===$('commandName').value);
}
async function loadCommandCatalog(live){
 const id=$('commandDevice').value,revision=++catalogRequest;
 if(!id){commandCatalog=null;commandCatalogNode=null;renderCommandClusters();return}
 commandLoading=true;commandCatalog=null;commandCatalogNode=null;renderCommandClusters();commandControls();
 $('commandMessage').textContent='';$('commandStatus').textContent=live?'Querying command lists on the device…':'Loading known commands…';
 try{
  const catalog=await api('commands?id='+encodeURIComponent(id)+(live?'&live=1':''));
  if(revision!==catalogRequest||$('commandDevice').value!==id)return;
  commandCatalog=catalog;commandCatalogNode=id;renderCommandClusters();
  const all=catalog.clusters.flatMap(cluster=>cluster.commands);
  const known=all.filter(command=>command.advertised).length;
  $('commandStatus').textContent=known+' advertised commands · '+(all.length-known)+' unconfirmed candidates · '+catalog.clusters.length+' clusters · SDK '+catalog.sdk_version+
   ' · Source: '+(catalog.source==='live'?'device query':'Matter Server cache')+
   (catalog.verification_error?' · Query failed; cached data retained: '+catalog.verification_error:'');
 }catch(error){if(revision===catalogRequest)$('commandStatus').textContent=error.message}
 finally{if(revision===catalogRequest){commandLoading=false;commandControls()}}
}
function renderCommandClusters(){
 options($('commandCluster'),(commandCatalog?.clusters||[]).map(cluster=>[
  cluster.endpoint+'/'+cluster.cluster_id,'Endpoint '+cluster.endpoint+' · '+cluster.name+
  ' (0x'+cluster.cluster_id.toString(16).toUpperCase()+') · '+cluster.commands.length+' commands']));
 renderCommands();
}
function renderCommands(){
 const cluster=currentCluster();
 options($('commandName'),(cluster?.commands||[]).map(command=>[String(command.id),
  (command.name||'Command without a schema')+' (#'+command.id+')'+(command.advertised?'':' · support unconfirmed')]));
 $('commandResponses').textContent=cluster?JSON.stringify(cluster.generated_responses,null,2):'No information available.';
 renderCommandParameters();
}
function schemaLabel(schema){
 if(schema.kind==='enum')return 'enumeration';
 if(schema.kind==='integer')return 'integer'+(schema.minimum===0?' (unsigned)':'');
 if(schema.kind==='number')return 'number';
 if(schema.kind==='bytes')return 'base64 bytes';
 if(schema.kind==='object')return 'JSON object';
 if(schema.kind==='array')return 'JSON array';
 if(schema.kind==='boolean')return 'boolean';
 return schema.kind==='string'?'text':'JSON';
}
function renderCommandParameters(){
 const command=currentCommand(),fields=$('commandFields');fields.replaceChildren();
 $('manualCommandField').hidden=!command||!!command.name;$('manualCommandName').value='';
 $('commandRequest').hidden=true;$('commandMessage').textContent='';
 $('commandTimed').value=command?.timed?'1000':'';
 $('payloadMode').value=command?.schema?'form':'json';$('commandPayloadJson').value='{}';
 $('commandSchema').textContent=command?.schema?JSON.stringify(command.schema,null,2):'The installed SDK does not describe this command. Enter its exact name and JSON parameters; the Matter Server must recognize the command to send it.';
 $('commandSupport').textContent=!command?'No known incoming commands in this cluster.':
  command.advertised?'Command advertised by the device'+(command.timed?' · Timed invoke required.':'.'):
  'SDK candidate: support has not been confirmed. Query the device commands; an attempt may return UnsupportedCommand.';
 const impact={
  RemoveFabric:'Removes the fabric specified in the parameters. If this is the Home Assistant fabric, the device may lose its HA connection.',
  RemoveNetwork:'Removes the specified network configuration. The device may lose connectivity.',
  UnlockDoor:'Unlocks the selected physical door lock.',
  OpenCommissioningWindow:'Opens a commissioning window on the device.'
 }[command?.name];
 $('commandImpact').hidden=!impact;$('commandImpact').textContent=impact||'';
 for(const field of command?.schema?.fields||[]){
  const group=document.createElement('div');group.className='parameter-field';group.dataset.field=field.name;
  const label=document.createElement('label');label.textContent=field.name;
  const hint=document.createElement('small');hint.textContent=schemaLabel(field)+(field.optional?' · optional':' · required')+(field.nullable?' · accepts null':'');
  let input;
  if(['boolean','enum'].includes(field.kind)){
   input=document.createElement('select');
   options(input,[['','Select…'],...(field.kind==='boolean'?[['true','true'],['false','false']]:field.values.map(item=>[String(item.value),item.name+' ('+item.value+')']))]);
  }else if(['object','array','json'].includes(field.kind)){
   input=document.createElement('textarea');input.rows=4;input.spellcheck=false;input.placeholder=field.kind==='array'?'[...]':'{...}';
  }else{
   input=document.createElement('input');input.type='text';input.autocomplete='off';
   if(['integer','number'].includes(field.kind))input.inputMode=field.kind==='integer'?'numeric':'decimal';
   if(field.kind==='bytes')input.placeholder='Base64';
  }
  input.classList.add('parameter-value');label.append(input);group.append(label,hint);
  if(field.optional||field.nullable){
   const mode=document.createElement('select');mode.className='field-mode';mode.setAttribute('aria-label','How to provide '+field.name);
   options(mode,[...(field.optional?[['omit','Omit parameter']]:[]),['value','Provide value'],...(field.nullable?[['null','Send null']]:[])]);
   mode.onchange=()=>{input.disabled=mode.value!=='value'};mode.onchange();group.append(mode);
  }
  fields.append(group);window.AppHelp?.parameter(group,field,command,currentCluster());
 }
 if(command?.schema&&!command.schema.fields.length)fields.textContent='This command has no parameters.';
 showPayloadEditor();commandControls();
}
function showPayloadEditor(){
 const raw=$('payloadMode').value==='json';
 $('jsonPayloadField').hidden=!raw;$('commandFields').hidden=raw;
}
function formCommandPayload(){
 const command=currentCommand();
 if($('payloadMode').value==='json'){
  const payload=JSON.parse($('commandPayloadJson').value);
  if(!payload||Array.isArray(payload)||typeof payload!=='object')throw Error('Parameters must be a JSON object.');
  return payload;
 }
 const payload={};
 for(const field of command.schema.fields){
  const group=[...$('commandFields').children].find(element=>element.dataset.field===field.name);
  const mode=group.querySelector('.field-mode')?.value||'value';
  if(mode==='omit')continue;if(mode==='null'){payload[field.name]=null;continue}
  const text=group.querySelector('.parameter-value').value;
  if(text===''&&field.kind!=='string'&&field.kind!=='bytes')throw Error('Enter '+field.name+'.');
  if(field.kind==='integer'){
   if(!/^-?\d+$/.test(text))throw Error(field.name+': enter a decimal integer.');
   payload[field.name]=text;
  }else if(field.kind==='number'){
   const value=Number(text);if(!Number.isFinite(value))throw Error(field.name+': invalid number.');payload[field.name]=value;
  }else if(field.kind==='boolean')payload[field.name]=text==='true';
  else if(field.kind==='enum')payload[field.name]=Number(text);
  else if(['object','array','json'].includes(field.kind))payload[field.name]=JSON.parse(text);
  else payload[field.name]=text;
 }
 return payload;
}
function commandRequest(){
 const cluster=currentCluster(),command=currentCommand();
 if(!command||commandCatalogNode!==$('commandDevice').value)throw Error('Load the commands for the selected device.');
 const body={id:$('commandDevice').value,endpoint:cluster.endpoint,cluster_id:cluster.cluster_id,command_id:command.id,
  command_name:command.name||$('manualCommandName').value.trim(),payload:formCommandPayload(),
  timeout:$('commandTimeout').value,timed_request_timeout_ms:$('commandTimed').value||null};
 if(!body.command_name)throw Error('Enter the exact name of this command in the Matter Server.');
 return body;
}
function previewCommand(){
 try{$('commandMessage').textContent='';const body=commandRequest();$('commandRequest').textContent=JSON.stringify(body,null,2);$('commandRequest').hidden=false}
 catch(error){$('commandMessage').textContent=error.message}
}
async function sendCommand(){
 let body;
 try{body=commandRequest()}catch(error){$('commandMessage').textContent=error.message;return}
 commandBusy=true;controls();$('commandMessage').textContent='Sending command…';
 $('commandRequest').textContent=JSON.stringify(body,null,2);$('commandRequest').hidden=false;
 try{
  const response=await api('command',body);
  $('commandResultMeta').textContent=body.command_name+' · '+localDate(response.timestamp)+' · '+response.elapsed_ms+' ms';
  $('commandResult').textContent=response.result_json;
  $('commandMessage').textContent='Command completed.';
  const item=document.createElement('details'),summary=document.createElement('summary'),pre=document.createElement('pre');
  summary.textContent=$('commandResultMeta').textContent;pre.textContent=response.result_json;item.append(summary,pre);$('commandHistory').prepend(item);
  while($('commandHistory').children.length>20)$('commandHistory').lastElementChild.remove();
 }catch(error){
  $('commandMessage').textContent=error.message;
  $('commandResultMeta').textContent=body.command_name+' · response not confirmed';
  $('commandResult').textContent=error.message+'\nNo automatic retry was made.';
 }finally{commandBusy=false;controls()}
}
for(const tab of TABS){
 $(tab+'Tab').onclick=()=>switchTab(tab);
 $(tab+'Tab').addEventListener('keydown',event=>{
  const index=TABS.indexOf(activeTab),last=TABS.length-1;
  const next={ArrowLeft:index?index-1:last,ArrowRight:index<last?index+1:0,Home:0,End:last}[event.key];
  if(next===undefined)return;
  event.preventDefault();switchTab(TABS[next],true);
 });
}
$('limitKind').onchange=()=>{controls();if(!samples.length)draw()};
$('commandDevice').onchange=()=>loadCommandCatalog(false);
$('loadCommands').onclick=()=>loadCommandCatalog(false);
$('verifyCommands').onclick=()=>loadCommandCatalog(true);
$('commandCluster').onchange=renderCommands;
$('commandName').onchange=renderCommandParameters;
$('payloadMode').onchange=showPayloadEditor;
$('previewCommand').onclick=previewCommand;$('sendCommand').onclick=sendCommand;
controls();action(refresh);tick();setInterval(tick,1000);
