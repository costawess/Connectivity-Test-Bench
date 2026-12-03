/* Commissioning tab of the Matter / Thread workspace: add devices with their Matter setup codes,
   one after another, and remove devices. Codes typed here are sent to this app's server only
   and are not stored in the browser. */
(()=>{
'use strict';
const help=window.AppHelp,panel=document.getElementById('commissioningPanel');
if(!panel)return;
const state={data:null,confirming:null,wasVisible:false,last:0,request:0,busy:false};
const STATES={queued:['Waiting','wait'],waiting:['Waiting for you','note'],commissioning:['Adding…','run'],naming:['Naming in Home Assistant…','run'],
 added:['Added','yes'],failed:['Failed','no'],cancelled:['Not started','wait']};
const ICONS={yes:'✓',no:'✕',note:'!',wait:'○',run:'…',maybe:'?'};

function stored(key,fallback){try{return JSON.parse(localStorage.getItem(key))??fallback}catch{return fallback}}
function store(key,value){try{localStorage.setItem(key,JSON.stringify(value))}catch{/* Storage can be blocked. */}}
function el(tag,text,className){const n=document.createElement(tag);if(text!=null)n.textContent=text;if(className)n.className=className;return n}
async function api(body){
 const response=await fetch('api/matter/commissioning',body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 let data;try{data=await response.json()}catch{throw Error('The app returned an invalid response (HTTP '+response.status+')')}
 if(!response.ok)throw Error(data.error||'HTTP '+response.status);
 return data;
}
function count(n,word){return `${n} ${word}${n===1?'':'s'}`}
function seconds(v){return typeof v==='number'?(v<90?Math.round(v)+' s':Math.floor(v/60)+' min '+String(Math.round(v%60)).padStart(2,'0')+' s'):'—'}
function visible(){return panel.isConnected&&!document.hidden&&!panel.closest('[hidden]')}
function heading(parent,tag,text,entry){const h=el(tag,text);parent.append(h);help.heading(h,entry);return h}
function field(label,node,...explanation){
 const wrap=el('div',null,'help-field'),head=el('div',null,'field-heading'),caption=el('label',label);
 node.id='commissioning-'+label.toLowerCase().replace(/[^a-z]+/g,'-').replace(/-$/,'');
 caption.htmlFor=node.id;head.append(caption,help.button([label,...explanation]));wrap.append(head,node);return wrap;
}
function check(label,key,fallback,...explanation){
 const wrap=el('div',null,'commissioning-check'),box=el('input'),caption=el('label');
 box.type='checkbox';box.id='commissioning-'+key;box.checked=stored('commissioning-'+key,fallback);caption.htmlFor=box.id;
 box.addEventListener('change',()=>store('commissioning-'+key,box.checked));
 caption.append(box,el('span',label));wrap.append(caption,help.button([label,...explanation]));return [wrap,box];
}
function button(label,explanation,action,parent,kind){
 const b=el('button',label);b.type='button';if(kind)b.classList.add('commissioning-'+kind);
 b.addEventListener('click',()=>perform(action,notice));parent.append(b);help.action(b,[label,...explanation]);return b;
}
function say(target,text,ok){target.textContent=text;target.className=ok?'commissioning-result':'commissioning-notice'}
async function perform(action,target){
 if(state.busy)return;state.busy=true;controls();
 try{await action()}catch(error){say(target,error.message,false)}
 finally{state.busy=false;controls()}
}
function badge(kind,text){const b=el('span',null,'commissioning-badge '+kind);b.append(el('span',ICONS[kind],'commissioning-icon'),text);return b}
function table(columns,rows,extra){
 const scroll=el('div',null,'table-scroll'),t=el('table',null,'commissioning-table'+(extra?' '+extra:'')),head=el('thead'),top=el('tr'),body=el('tbody');
 for(const c of columns){const th=el('th',c);th.scope='col';top.append(th)}
 head.append(top);for(const row of rows)body.append(row);t.append(head,body);scroll.append(t);return scroll;
}
function cell(main,detail,className){const td=el('td');if(main instanceof Node)td.append(main);else td.append(el('span',main??'—'));if(detail)td.append(el('small',detail));if(className)td.className=className;return td}

// Layout -------------------------------------------------------------------------------------

const add=el('section');panel.append(add);
heading(add,'h2','Add devices',['Add devices','Add Matter devices with their setup code only: the text of the QR code (starting with MT:) or the 11- or 21-digit manual pairing code printed on the device or its box.','Enter one code per line to add several devices one after another. Optionally add a comma and a name; the device gets that name in Home Assistant.','Devices are added to Home Assistant\'s Matter Server, so they appear in Home Assistant like devices added from the companion app.']);
add.append(el('p','Add one or more Matter devices with only their setup code.','commissioning-question'));
const readiness=el('div',null,'commissioning-readiness');add.append(readiness);
const form=el('div',null,'commissioning-form');add.append(form);
const codes=el('textarea');codes.rows=6;codes.spellcheck=false;codes.autocomplete='off';
codes.placeholder='MT:Y.K9042C00KA0648G00, Kitchen sensor\n3497-011-2332, Front door\n…';
form.append(field('Matter codes',codes,'One device per line: the QR code text (MT:…) or the manual pairing code, with spaces or dashes if you like.','Optionally follow the code with a comma and a name, for example: 3497-011-2332, Front door.','A barcode scanner that types like a keyboard can scan the QR codes one after another into this box.','Codes are sent to this app only. They are kept in memory until the device is added or the list is cleared, and are never saved or logged.'));
const codeCount=el('p',null,'commissioning-note');form.append(codeCount);
codes.addEventListener('input',()=>{const n=codes.value.split(/\r?\n/).filter(l=>l.trim()).length;codeCount.textContent=n?count(n,'device')+' in the list':''});
const options=el('div',null,'commissioning-options');form.append(options);
const method=el('select');
for(const [value,label] of [['auto','Automatic'],['bluetooth','Bluetooth and network (new devices)'],['network','Network only (devices already on the network)']]){const o=el('option',label);o.value=value;method.append(o)}
method.value=stored('commissioning-method','auto');method.addEventListener('change',()=>store('commissioning-method',method.value));
options.append(field('Find devices by',method,'Automatic uses Bluetooth when the Matter Server has a Bluetooth adapter, and the network otherwise.','Bluetooth and network: for new or factory-reset devices. The device must be close to the computer running Home Assistant; Bluetooth proxies cannot be used for this.','Network only: for devices already on your network, for example a device shared from Apple Home, Google Home, or SmartThings with a new pairing code.'));
const [waitBox,waitInput]=check('Wait for me before each device','wait',false,'After each device, the run pauses so you can power on or reset the next one. Press Continue when it is ready.','Without this, the devices are added one after another without stopping. New devices usually advertise for about 15 minutes after power-on.');
const [continueBox,continueInput]=check('Continue after a failure','continue',true,'When a device cannot be added, go on with the next one. Retry failed tries the failed devices again afterwards.','When off, the run stops at the first failure.');
options.append(waitBox,continueBox);
const actions=el('div',null,'actions commissioning-actions');form.append(actions);
const startButton=button('Add devices',['Add the devices in the list one after another.','The code box is emptied once the run starts. No experiment can start while a device is being added.'],start,actions,'primary');
const continueButton=button('Continue',['Add the next device. Use it when the run waits for you and the next device is ready.'],()=>act('continue'),actions,'primary');
const stopButton=button('Stop',['Do not add the remaining devices. A device that is being added cannot be interrupted, so the run stops after it.'],()=>act('stop'),actions,'stop');
const retryButton=button('Retry failed',['Try the devices that failed or were not started again, with the same settings.'],()=>act('retry'),actions);
const clearButton=button('Clear list',['Remove the finished run from this page. Codes still kept for retrying are forgotten.'],()=>act('clear'),actions);
const notice=el('p',null,'commissioning-notice');notice.setAttribute('role','status');
const jobStatus=el('p',null,'commissioning-status');jobStatus.setAttribute('aria-live','polite');
const jobBox=el('div');
const tips=el('details',null,'commissioning-tips');
tips.append(el('summary','If a device cannot be added'));
const tipList=el('ul');
for(const tip of ['New devices must be factory new or reset, powered, and in pairing mode. Many advertise for only about 15 minutes after power-on; power them off and on again to restart.',
 'Bluetooth: keep the device close to the computer running Home Assistant. The Matter Server uses its own Bluetooth adapter; Bluetooth proxies do not work for this.',
 'Thread devices need the Thread network set on the Matter Server and a working Thread border router. Use Home Assistant\'s Thread network above.',
 'A device already in another app (Apple Home, Google Home, SmartThings): open its pairing mode for another app there, then add the new code with Network only. Such codes expire after a few minutes.',
 'A device removed while it was offline still belongs to this Home Assistant: factory reset it before adding it again.',
 'If a run timed out, the Matter Server may still have finished. Check the device list below before retrying.'])tipList.append(el('li',tip));
tips.append(tipList);
add.append(notice,jobStatus,jobBox,tips);

const remove=el('section');panel.append(remove);
heading(remove,'h2','Remove devices',['Remove devices','Every device on Home Assistant\'s Matter Server. Remove takes a device out of Matter and out of Home Assistant.','The Matter Server asks the device to leave this Home Assistant. A device that is asleep or offline does not get that request: factory reset it before adding it again.','Removal is not possible while an experiment runs.']);
const removeBar=el('div',null,'commissioning-toolbar');remove.append(removeBar);
const search=el('input');search.type='search';search.placeholder='Name, area, product, or node';search.autocomplete='off';
removeBar.append(field('Search',search,'Show only devices whose name, area, manufacturer, product, or node number contains this text.'));
search.addEventListener('input',renderDevices);
const removeActions=el('div',null,'actions');removeBar.append(removeActions);
const refreshButton=button('Refresh',['Read the device list and the Matter Server status again.'],()=>load(true),removeActions);
const removeNotice=el('p',null,'commissioning-notice');removeNotice.setAttribute('role','status');
const devicesBox=el('div');remove.append(removeNotice,devicesBox);

// Data ---------------------------------------------------------------------------------------

async function load(){
 const request=++state.request;
 try{
  const data=await api();
  if(request!==state.request)return;
  state.data=data;state.last=Date.now();render();
 }catch(error){if(request===state.request){say(notice,error.message,false);state.last=Date.now()}}
}
async function act(action,extra={}){
 notice.textContent='';
 const result=await api({action,...extra});
 if(result.job!==undefined&&state.data)state.data.job=result.job;
 render();await load();
 return result;
}
async function start(){
 if(!codes.value.trim())throw Error('Enter at least one Matter code.');
 const network_only={auto:null,bluetooth:false,network:true}[method.value];
 await act('start',{codes:codes.value,network_only,confirm_each:waitInput.checked,continue_on_error:continueInput.checked});
 codes.value='';codes.dispatchEvent(new Event('input'));
}
async function useThread(){
 const result=await act('thread');
 say(notice,`The Matter Server now uses the Thread network ${result.thread.name||''}${result.thread.channel!=null?' (channel '+result.thread.channel+')':''}.`,true);
}

// Rendering ----------------------------------------------------------------------------------

function controls(){
 const job=state.data?.job,active=job&&['running','waiting','stopping'].includes(job.state),blocked=!!state.data?.experiment;
 startButton.disabled=state.busy||active||blocked||!state.data;
 continueButton.closest('.help-action').hidden=job?.state!=='waiting';continueButton.disabled=state.busy;
 stopButton.disabled=state.busy||!active||job.stop_requested;
 retryButton.disabled=state.busy||active||blocked||!job?.retryable;
 clearButton.disabled=state.busy||!job||active;
 refreshButton.disabled=state.busy;
 for(const b of devicesBox.querySelectorAll('button'))b.disabled=state.busy||blocked||(b.dataset.remove&&state.data?.command_busy);
}
function render(){
 const data=state.data;if(!data)return;
 renderReadiness(data);renderJob(data.job);renderDevices();controls();
}
function renderReadiness(data){
 const s=data.server||{},items=[];
 items.push(s.bluetooth===true?badge('yes','Bluetooth commissioning available'):s.bluetooth===false?badge('no','No Bluetooth on the Matter Server: only devices already on the network can be added'):badge('maybe','Bluetooth support unknown (older Matter Server)'));
 const preferred=(data.thread_networks||[]).find(n=>n.preferred);
 const thread=el('div',null,'commissioning-ready-item');
 thread.append(s.thread_set?badge('yes','Thread network set on the Matter Server'):badge('note','No Thread network set on the Matter Server: new Thread devices cannot join'));
 if(preferred){
  const b=el('button',`${s.thread_set?'Set again to':'Use'} Home Assistant's Thread network: ${preferred.name||'preferred network'}${preferred.channel!=null?' (channel '+preferred.channel+')':''}`);
  b.type='button';b.className='commissioning-link';b.addEventListener('click',()=>perform(useThread,notice));
  help.action(b,['Use Home Assistant\'s Thread network','Give the Matter Server the credentials of Home Assistant\'s preferred Thread network, so new Thread devices join it.','The credentials go from Home Assistant to the Matter Server directly; they are not shown or stored by this app.']);
  thread.append(b);
 }else if(data.thread_error)thread.append(el('small','Home Assistant Thread networks unavailable: '+data.thread_error));
 else if(!s.thread_set)thread.append(el('small','Home Assistant has no preferred Thread network. Set one in Settings › Devices & services › Thread.'));
 items.push(thread);
 items.push(s.wifi_set?badge('yes','Wi-Fi credentials set'):badge('maybe','No Wi-Fi credentials on the Matter Server (needed only for new Wi-Fi devices)'));
 if(data.experiment)items.push(badge('note',data.experiment));
 readiness.replaceChildren(...items.map(i=>{if(i.classList.contains('commissioning-ready-item'))return i;const w=el('div',null,'commissioning-ready-item');w.append(i);return w}));
}
function renderJob(job){
 if(!job){jobStatus.textContent='';jobBox.replaceChildren();return}
 const c=job.counts||{},total=job.items.length,done=(c.added||0)+(c.failed||0)+(c.cancelled||0);
 const current=job.items.find(i=>['commissioning','naming','waiting'].includes(i.state));
 const who=i=>i.name?`${i.name} (${i.label})`:i.label;
 jobStatus.textContent=job.state==='waiting'?`Get device ${current.index} of ${total} ready: ${who(current)}. Then press Continue.`
  :job.state==='stopping'?`Stopping after the current device… ${done} of ${total} done.`
  :job.state==='running'?`Adding device ${current?current.index:done+1} of ${total}${current?': '+who(current):''} · ${c.added||0} added · ${c.failed||0} failed`
  :`Finished: ${count(c.added||0,'device')} added${c.failed?', '+c.failed+' failed':''}${c.cancelled?', '+c.cancelled+' not started':''}.`;
 jobBox.replaceChildren(table(['#','Device','Status','Node','Time','Details'],job.items.map(i=>{
  const tr=el('tr'),[label,kind]=STATES[i.state]||[i.state,'maybe'];
  const details=i.error||(i.state==='added'?(i.named?'Named in Home Assistant':i.name_error||(i.name?null:'Name it in Home Assistant if you like')):null);
  tr.append(cell(String(i.index)),cell(i.name||i.label,i.name?i.label:`Line ${i.line}`),cell(badge(kind,label)),cell(i.node_id!=null?'#'+i.node_id:'—'),
   cell(seconds(i.duration_s)),cell(details||'—',null,i.state==='failed'?'commissioning-error':i.name_error?'commissioning-warning':null));
  return tr;
 })));
}
function renderDevices(){
 const data=state.data;if(!data)return;
 const query=search.value.trim().toLowerCase();
 const shown=data.devices.filter(d=>!query||[d.name,d.area,d.manufacturer,d.product,d.id,'node '+d.id,'#'+d.id].some(v=>v&&String(v).toLowerCase().includes(query)));
 if(!data.devices.length){devicesBox.replaceChildren(el('p','No devices on the Matter Server.','commissioning-empty'));return}
 if(!shown.length){devicesBox.replaceChildren(el('p','No device matches the search.','commissioning-empty'));return}
 devicesBox.replaceChildren(table(['Device','Status',''],shown.map(d=>{
  const tr=el('tr'),act=el('td',null,'commissioning-row-actions');
  if(state.confirming===d.id){
   act.append(el('span',`Remove ${d.name} from Matter and Home Assistant?`,'commissioning-confirm'));
   const yes=el('button','Remove');yes.type='button';yes.className='commissioning-stop';yes.dataset.remove='1';
   yes.addEventListener('click',()=>perform(()=>removeDevice(d),removeNotice));
   const no=el('button','Cancel');no.type='button';no.addEventListener('click',()=>{state.confirming=null;renderDevices();controls()});
   act.append(yes,no);
  }else{
   const b=el('button','Remove…');b.type='button';b.dataset.remove='1';b.setAttribute('aria-label','Remove '+d.name);
   b.addEventListener('click',()=>{state.confirming=d.id;removeNotice.textContent='';renderDevices();controls();devicesBox.querySelector('.commissioning-stop')?.focus()});
   act.append(b);
  }
  const product=[d.manufacturer,d.product].filter(Boolean).join(' ')||(d.interviewed?null:'Not fully added: no device information');
  tr.append(cell(d.name,[product,d.area,'Node #'+d.id].filter(Boolean).join(' · ')),cell(badge(d.available?'yes':'no',d.available?'Available':'Unavailable')),act);
  return tr;
 }),'commissioning-devices'));
}
async function removeDevice(d){
 const result=await api({action:'remove',node_id:d.id,confirm:true});
 state.confirming=null;
 say(removeNotice,result.removed.was_available
  ?`${d.name} (node #${d.id}) was removed from Matter and Home Assistant. If it did not receive the request, factory reset it before adding it again.`
  :`${d.name} (node #${d.id}) was removed from Matter and Home Assistant. It was unavailable, so it still belongs to this Home Assistant: factory reset it before adding it again.`,true);
 await load();
}

// Refresh while visible ----------------------------------------------------------------------

function tick(){
 const now=visible(),job=state.data?.job,active=job&&['running','waiting','stopping'].includes(job.state);
 if(now&&(!state.wasVisible||Date.now()-state.last>(active?1500:20000)))load();
 state.wasVisible=now;
}
setInterval(tick,1500);
controls();tick();
})();
