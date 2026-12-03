/* Live reported Thread/Matter topology. Activity belongs to nodes, not inferred packet routes. */
(()=>{
'use strict';
const panel=document.getElementById('networkMapPanel');if(!panel)return;
const help=window.AppHelp,NS='http://www.w3.org/2000/svg';
const state={data:null,devices:new Map(),loading:false,last:0,visible:false,selection:null,positions:new Map(),signature:'',view:null};
function el(tag,text,cls){const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n}
function svg(tag,attrs,text){const n=document.createElementNS(NS,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);if(text!=null)n.textContent=text;return n}
function fmt(v,unit=''){return typeof v==='number'&&Number.isFinite(v)?Number(v.toFixed(1)).toLocaleString('en-GB')+(unit?' '+unit:''):'Unknown'}
function when(v){return v?new Date(v).toLocaleString('en-GB'):'Not observed'}
function title(parent,tag,text,...lines){const h=el(tag,text);parent.append(h);help.heading(h,[text,...lines]);return h}
function button(text,action,parent){const b=el('button',text);b.type='button';b.addEventListener('click',action);parent.append(b);return b}
function visible(){return panel.isConnected&&!document.hidden&&!panel.closest('[hidden]')}
async function api(path){const r=await fetch(path);const data=await r.json();if(!r.ok)throw Error(data.error||'HTTP '+r.status);return data}
function name(id){return state.data?.nodes.find(n=>n.id===id)?.name||id}
function level(item){return item.alerts.some(a=>a.level==='error')?'error':item.alerts.length?'warning':'normal'}
function latestActivity(n){return [n.activity?.last_report_at,n.activity?.last_read_at].filter(Boolean).sort((a,b)=>Date.parse(b)-Date.parse(a))[0]}
function active(n){return Date.now()-(Date.parse(latestActivity(n))||0)<10000}
const section=el('section');panel.append(section);
title(section,'h2','Thread / Matter network map','Lines are direct neighbor relationships reported by Thread devices. Positions are a layout, not physical locations. A neighbor without a matching Matter identity stays unidentified.','Pulsing rings mean a report, event or app read was observed recently for that device. They do not identify the route of a packet.','This view reads the Matter Server cache and listens to reports it already forwards. It does not probe devices.');
section.append(el('p','Explore reported links, recent activity and connectivity alerts. Hover, focus or select a device or link for details.','map-intro'));
const toolbar=el('div',null,'map-toolbar'),search=el('input');search.type='search';search.placeholder='Device, area or address';search.id='map-search';
const searchLabel=el('label','Find a device');searchLabel.htmlFor=search.id;searchLabel.append(search);toolbar.append(searchLabel);
const liveWrap=el('label',null,'map-live'),live=el('input');live.type='checkbox';live.checked=true;live.id='map-live';liveWrap.append(live,' Live updates');toolbar.append(liveWrap);
button('Refresh',()=>refresh(true),toolbar);section.append(toolbar);
const status=el('p',null,'map-status');status.setAttribute('role','status');section.append(status);
const summary=el('div',null,'map-summary');section.append(summary);
const legend=el('p',null,'map-legend');
for(const [cls,text] of [['device','Matter device'],['router','Thread router / leader'],['unknown','Unidentified neighbor'],['activity','Recent activity'],['warning','Warning'],['error','Unavailable / fault']]){
 const item=el('span'),icon=el('i',null,'map-key '+cls);icon.setAttribute('aria-hidden','true');item.append(icon,text);legend.append(item);
}
section.append(legend);
const controls=el('div',null,'map-controls');
button('Zoom in',()=>zoom(.8),controls);button('Zoom out',()=>zoom(1.25),controls);button('Fit map',()=>{state.view=null;applyView()},controls);section.append(controls);
const graphBox=el('div',null,'map-canvas');graphBox.setAttribute('aria-label','Network map. Drag empty space to pan; use the zoom buttons to inspect.');section.append(graphBox);
const graphNote=el('p','Lines show cached neighbor relationships; the age of a cached table is unknown until a new neighbor-table report is observed. No report activity can also mean unchanged values or a sleeping device.','map-note');section.append(graphNote);
const details=el('div',null,'map-details');details.setAttribute('role','region');details.setAttribute('aria-label','Selected device or link');details.hidden=true;section.append(details);
const alertsSection=el('section');panel.append(alertsSection);
title(alertsSection,'h2','Connectivity alerts','Availability is what the Matter Server reports. A link warning uses LQI <= 1 or RSSI <= -80 dBm; these are app warning thresholds, not proof of failure.','Failures count recent read attempts already made by the app. Sleepy devices can time out while asleep. No additional read is sent by this map.');
const alertsBox=el('div');alertsSection.append(alertsBox);
const activitySection=el('section');panel.append(activitySection);
title(activitySection,'h2','Observed data activity','Reports are changed attributes forwarded by the Matter Server; events use its existing event stream. Initial cache values are not counted as new reports.','Counts cover the last 60 seconds since listening started. They measure forwarded messages and retained app read attempts, not radio bytes or all network packets. Some unchanged reports are not forwarded.','The stream runs while this map requests updates and stops after 30 seconds without refreshes. Report counts use a bounded buffer; a >= marker indicates a lower bound.');
const activityBox=el('div');activitySection.append(activityBox);
const recentDetails=el('details',null,'map-recent'),recentTitle=el('summary','Recent reports and events'),recentBox=el('div');recentDetails.append(recentTitle,recentBox);activitySection.append(recentDetails);
const tip=el('div',null,'map-tooltip');tip.hidden=true;tip.id='map-tooltip';tip.setAttribute('role','tooltip');document.body.append(tip);
function hideTip(){tip.hidden=true}
function table(columns,rows){const wrap=el('div',null,'table-scroll'),t=el('table'),head=el('thead'),tr=el('tr'),body=el('tbody');for(const c of columns){const th=el('th',c);th.scope='col';tr.append(th)}head.append(tr);for(const cells of rows){const row=el('tr');for(const c of cells){const td=el('td');td.append(c instanceof Node?c:document.createTextNode(String(c??'Unknown')));row.append(td)}body.append(row)}t.append(head,body);wrap.append(t);return wrap}
function rowDetails(items){const list=el('dl');for(const [k,v] of items){list.append(el('dt',k),el('dd',v==null?'Unknown':String(v)))}return list}
function activityLabel(n){if(n.kind==='neighbor')return 'Identity not matched';if(active(n))return 'Activity observed';return n.available===false?'Unavailable':n.available===true?'Available (Matter Server)':'Availability unknown'}
function content(item,type,compact=false){
 const box=el('div');
 if(type==='node'){
  const n=item,a=n.activity||{};
  box.append(el('h3',n.name),el('p',activityLabel(n),'map-detail-status'));
  const rows=[['Matter node',n.node_id?'#'+n.node_id:'Unidentified Thread neighbor'],['Area',n.area],['Transport / role',n.transport+' / '+(n.role_name||'Unknown')],
   ['Manufacturer / model',[n.manufacturer,n.model].filter(Boolean).join(' / ')||null],['Extended address',n.address],['Network',n.network_name],['Channel',n.channel],
   ['RLOC16',n.rloc16==null?null:'0x'+n.rloc16.toString(16).toUpperCase().padStart(4,'0')],['Partition',n.partition_id],['Battery',n.battery_percent==null?null:fmt(n.battery_percent,'%')]];
  if(n.kind==='matter')rows.push(['Reports / events (60 s)',(a.lower_bound?'>= ':'')+(a.reports_60s||0)+' / '+(a.events_60s||0)],['App reads / failed (60 s)',(a.reads_60s||0)+' / '+(a.failures_60s||0)],
   ['Last forwarded activity',when(a.last_report_at)],['Latest attribute / event',a.last_name],['Last app read',when(a.last_read_at)],['Neighbor table update',n.neighbor_updated_at?when(n.neighbor_updated_at):'Cached; measurement time unknown'],
   ['TX / RX frames (cumulative)',fmt(n.counters?.tx_total)+' / '+fmt(n.counters?.rx_total)],['TX retries (cumulative)',fmt(n.counters?.tx_retries)],['Parent changes (cumulative)',fmt(n.counters?.parent_changes)]);
  box.append(rowDetails(rows));
 }else{
  box.append(el('h3',name(item.source)+' - '+name(item.target)),el('p','Reported direct neighbor link. RSSI and LQI describe reception at the observing device.','map-detail-status'));
  for(const o of item.observations){
   box.append(el('h4','Observed by '+name(o.observer)),rowDetails([
    ['Last / average RSSI',fmt(o.rssi,'dBm')+' / '+fmt(o.average_rssi,'dBm')],['Link quality',fmt(o.lqi)+' / 3'],['Neighbor age',fmt(o.age_s,'s')],
    ['Neighbor listed as child',o.is_child==null?'Unknown':o.is_child?'Yes':'No'],['Frame error rate (raw)',o.frame_error_rate_raw],['Table source','Matter Server cache; measurement time may be unknown']]));
  }
 }
 for(const a of item.alerts)box.append(el('p',a.text,'map-alert '+a.level));
 if(compact)box.append(el('small','Select to keep these details open.'));
 return box;
}
function showTip(item,type,event){
 tip.replaceChildren(content(item,type,true));tip.hidden=false;
 const r=tip.getBoundingClientRect(),x=event.clientX,y=event.clientY;
 tip.style.left=Math.max(8,Math.min(x+16,innerWidth-r.width-8))+'px';tip.style.top=Math.max(8,Math.min(y+12,innerHeight-r.height-8))+'px';
}
function select(item,type){state.selection={id:item.id,type};details.replaceChildren(content(item,type));button('Close details',()=>{details.hidden=true;state.selection=null},details);details.hidden=false;hideTip()}
function interactive(node,item,type){
 node.setAttribute('tabindex','0');node.setAttribute('role','button');node.setAttribute('aria-label',type==='node'?item.name+', '+activityLabel(item):'Reported link: '+name(item.source)+' to '+name(item.target));
 node.addEventListener('pointerenter',e=>showTip(item,type,e));node.addEventListener('pointermove',e=>showTip(item,type,e));node.addEventListener('pointerleave',hideTip);
 node.addEventListener('focus',()=>{const r=node.getBoundingClientRect();showTip(item,type,{clientX:r.right,clientY:r.top})});node.addEventListener('blur',hideTip);
 node.addEventListener('click',()=>select(item,type));node.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select(item,type)}else if(e.key==='Escape')hideTip()});
}
let graph=null,base={x:0,y:0,w:1100,h:600};
function applyView(){if(graph){const v=state.view||base;graph.setAttribute('viewBox',`${v.x} ${v.y} ${v.w} ${v.h}`)}}
function zoom(scale){const v=state.view||base,w=Math.min(base.w*3,Math.max(250,v.w*scale)),h=w*base.h/base.w;state.view={x:v.x+(v.w-w)/2,y:v.y+(v.h-h)/2,w,h};applyView();hideTip()}
function layout(nodes,edges){
 const signature=nodes.map(n=>n.id).sort().join('|')+';'+edges.map(e=>e.id).sort().join('|');
 if(signature===state.signature)return;state.signature=signature;state.view=null;
 const degree=new Map(nodes.map(n=>[n.id,0]));for(const e of edges){degree.set(e.source,degree.get(e.source)+1);degree.set(e.target,degree.get(e.target)+1)}
 const linked=nodes.filter(n=>degree.get(n.id)>0).sort((a,b)=>a.id.localeCompare(b.id)),isolated=nodes.filter(n=>!degree.get(n.id)).sort((a,b)=>a.id.localeCompare(b.id));
 const linkedH=Math.max(420,Math.ceil(linked.length/7)*100),height=linked.length?linkedH:70;
 base={x:0,y:0,w:1100,h:Math.max(430,height+Math.ceil(isolated.length/6)*110+50)};
 const positions=new Map(linked.map((n,i)=>{const a=i/linked.length*Math.PI*2,r=degree.get(n.id)>1?120:250;return[n.id,{x:550+Math.cos(a)*r,y:linkedH/2+Math.sin(a)*Math.min(r,linkedH*.32)}]}));
 // Deterministic force layout. Large maps use the initial rings to avoid quadratic work.
 if(linked.length<=180)for(let step=0;step<110;step++){
  const forces=new Map(linked.map(n=>[n.id,{x:0,y:0}]));
  for(let i=0;i<linked.length;i++)for(let j=i+1;j<linked.length;j++){
   const a=positions.get(linked[i].id),b=positions.get(linked[j].id),dx=a.x-b.x||.1,dy=a.y-b.y||.1,d=Math.max(12,Math.hypot(dx,dy)),f=Math.min(12,15000/(d*d));
   const fa=forces.get(linked[i].id),fb=forces.get(linked[j].id);fa.x+=dx/d*f;fa.y+=dy/d*f;fb.x-=dx/d*f;fb.y-=dy/d*f;
  }
  for(const e of edges){const a=positions.get(e.source),b=positions.get(e.target);if(!a||!b)continue;const dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)||1,f=(d-170)*.025,fa=forces.get(e.source),fb=forces.get(e.target);fa.x+=dx/d*f;fa.y+=dy/d*f;fb.x-=dx/d*f;fb.y-=dy/d*f}
  for(const n of linked){const p=positions.get(n.id),f=forces.get(n.id);p.x=Math.max(90,Math.min(1010,p.x+f.x));p.y=Math.max(65,Math.min(linkedH-70,p.y+f.y))}
 }
 isolated.forEach((n,i)=>positions.set(n.id,{x:100+(i%6)*180,y:height+55+Math.floor(i/6)*110}));state.positions=positions;
}
function renderGraph(data){
 layout(data.nodes,data.edges);const focused=document.activeElement?.getAttribute('data-map-id');
 graph=svg('svg',{viewBox:'0 0 1100 600',class:'thread-map',role:'group','aria-label':'Reported Thread topology. Devices and links can be focused and selected.'});
 const connected=new Set(data.edges.flatMap(e=>[e.source,e.target]));
 if(data.nodes.some(n=>!connected.has(n.id))){const y=Math.min(...data.nodes.filter(n=>!connected.has(n.id)).map(n=>state.positions.get(n.id).y))-42;graph.append(svg('text',{x:25,y,class:'map-group-label'},'No reported Thread link / other Matter transport'))}
 for(const edge of data.edges){
  const a=state.positions.get(edge.source),b=state.positions.get(edge.target);if(!a||!b)continue;
  const group=svg('g',{class:'map-edge '+level(edge),'data-map-id':edge.id});group.append(svg('line',{x1:a.x,y1:a.y,x2:b.x,y2:b.y,class:'map-edge-line'}),svg('line',{x1:a.x,y1:a.y,x2:b.x,y2:b.y,class:'map-edge-hit'}));interactive(group,edge,'edge');graph.append(group);
 }
 for(const n of data.nodes){
  const p=state.positions.get(n.id),router=[5,6].includes(n.role),unknown=n.kind==='neighbor';
  const group=svg('g',{transform:`translate(${p.x},${p.y})`,class:`map-node ${unknown?'unknown':router?'router':'device'} ${level(n)}${active(n)&&live.checked?' active':''}`,'data-map-id':n.id,'data-node':n.id});
  group.append(svg('circle',{r:31,class:'map-pulse'}),svg('circle',{r:24,class:'map-node-body'}),svg('text',{y:5,'text-anchor':'middle',class:'map-node-symbol'},unknown?'?':n.alerts.length?'!':router?'R':'M'));
  const label=n.name.length>26?n.name.slice(0,24)+'...':n.name;
  group.append(svg('text',{y:47,'text-anchor':'middle',class:'map-node-label'},label),svg('text',{y:64,'text-anchor':'middle',class:'map-node-caption'},unknown?'Thread neighbor':n.role_name==='Unknown'?n.transport:n.role_name));
  interactive(group,n,'node');graph.append(group);
 }
 let drag=null;
 graph.addEventListener('pointerdown',e=>{if(e.button!==0||e.target.closest('[role="button"]'))return;drag={x:e.clientX,y:e.clientY,v:{...(state.view||base)}};graph.setPointerCapture(e.pointerId);hideTip()});
 graph.addEventListener('pointermove',e=>{if(!drag)return;const r=graph.getBoundingClientRect();state.view={...drag.v,x:drag.v.x-(e.clientX-drag.x)*drag.v.w/r.width,y:drag.v.y-(e.clientY-drag.y)*drag.v.h/r.height};applyView()});
 graph.addEventListener('pointerup',()=>{drag=null});graph.addEventListener('pointercancel',()=>{drag=null});
 graphBox.replaceChildren(graph);applyView();filter();
 if(focused){const target=[...graph.querySelectorAll('[data-map-id]')].find(n=>n.getAttribute('data-map-id')===focused);target?.focus({preventScroll:true});hideTip()}
}
function filter(){
 const text=search.value.trim().toLowerCase(),matched=new Set((state.data?.nodes||[]).filter(n=>[n.name,n.area,n.address,n.node_id,n.network_name].some(v=>String(v||'').toLowerCase().includes(text))).map(n=>n.id));
 for(const g of graphBox.querySelectorAll('.map-node'))g.classList.toggle('dimmed',!!text&&!matched.has(g.getAttribute('data-node')));
 for(const g of graphBox.querySelectorAll('.map-edge')){const edge=state.data.edges.find(e=>e.id===g.getAttribute('data-map-id'));g.classList.toggle('dimmed',!!text&&!matched.has(edge.source)&&!matched.has(edge.target))}
}
search.addEventListener('input',filter);
function render(){
 const data=state.data;if(!data)return;
 for(const n of data.nodes){const d=state.devices.get(n.node_id);if(d){n.name=d.name||n.name;n.area=d.area||null}}
 status.textContent=`${live.checked?'Live updates every 3 s':'Updates paused'} | Reports: ${data.stream.state.replaceAll('_',' ')} | Refreshed ${when(data.timestamp)}`;
 summary.replaceChildren();
 for(const [label,value] of [['Matter devices',data.nodes.filter(n=>n.kind==='matter').length],['Reported links',data.edges.length],['Unidentified neighbors',data.nodes.filter(n=>n.kind==='neighbor').length],['Devices with alerts',data.nodes.filter(n=>n.alerts.length).length]]){
  const card=el('div');card.append(el('strong',value),el('span',label));summary.append(card);
 }
 renderGraph(data);
 if(state.selection){const item=(state.selection.type==='node'?data.nodes:data.edges).find(i=>i.id===state.selection.id);if(item)select(item,state.selection.type);else{details.hidden=true;state.selection=null}}
 alertsBox.replaceChildren();
 if(!data.alerts.length)alertsBox.append(el('p','No connectivity alerts in the available data.','map-note'));
 for(const a of data.alerts){const line=el('div',null,'map-alert-row '+a.level);line.append(el('span',a.level==='error'?'!':'\u26a0','map-alert-icon'));const text=el('span',a.text);line.append(text);if(a.node){const n=data.nodes.find(n=>n.id===a.node);if(n)button(n.name,()=>select(n,'node'),line)}alertsBox.append(line)}
 const matter=data.nodes.filter(n=>n.kind==='matter');
 activityBox.replaceChildren(matter.length?table(['Device','State','Reports / events (60 s)','App reads / failed (60 s)','Latest activity'],matter.map(n=>{
  const a=n.activity,b=el('button',n.name);b.type='button';b.addEventListener('click',()=>select(n,'node'));return[b,activityLabel(n),(a.lower_bound?'>= ':'')+a.reports_60s+' / '+a.events_60s,a.reads_60s+' / '+a.failures_60s,when(latestActivity(n))];
 })):el('p','No Matter devices in the Matter Server cache.','map-note'));
 recentBox.replaceChildren(data.recent.length?table(['Observed at','Device','Type','Attribute / event'],data.recent.map(r=>[when(r.timestamp),name('matter:'+r.node_id),r.kind,r.name])):el('p','No forwarded reports or events observed yet.','map-note'));
 if(!data.nodes.length)graphBox.replaceChildren(el('p','No devices found. Check the Matter Server connection and refresh.','map-note'));
}
async function refresh(inventory=false){
 if(state.loading)return;state.loading=true;hideTip();
 try{
  if(inventory||!state.devices.size){try{const devices=await api('api/devices');state.devices=new Map(devices.map(d=>[String(d.id),d]))}catch{/* Raw Matter names remain available. */}}
  state.data=await api('api/thread/map');state.last=Date.now();status.classList.remove('map-error');render();
 }catch(error){status.textContent=error.message+' Last successful refresh: '+when(state.data?.timestamp);status.classList.add('map-error')}
 finally{state.loading=false}
}
live.addEventListener('change',()=>{if(live.checked)refresh();else{hideTip();render()}});
function tick(){const shown=visible();if(!shown)hideTip();if(shown&&(!state.visible||live.checked&&Date.now()-state.last>3000))refresh();state.visible=shown}
addEventListener('scroll',hideTip,{passive:true});addEventListener('resize',hideTip);addEventListener('keydown',e=>{if(e.key==='Escape')hideTip()});
setInterval(tick,1000);tick();
})();
