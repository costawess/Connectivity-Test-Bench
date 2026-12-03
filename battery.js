/* Battery tab of the Matter / Thread workspace. One row per battery-powered device: the battery
   level over time with its trend, and beside it the drain rate, the estimated remaining time, and
   how many values the device sent. It reads Home Assistant history and this app's records only;
   nothing is sent to the devices. */
(()=>{
'use strict';
const help=window.AppHelp,panel=document.getElementById('batteryPanel');
if(!panel)return;
const SVG='http://www.w3.org/2000/svg',SOON_DAYS=30;
const SORTS=[['remaining','Shortest remaining time'],['drain','Fastest drain'],['level','Lowest level'],['name','Name']];
const state={data:null,request:0,wasVisible:false,last:0};
const narrow=matchMedia('(max-width:760px)');  // Phones get a smaller drawing, so text stays readable.

function stored(key,fallback){try{return JSON.parse(localStorage.getItem(key))??fallback}catch{return fallback}}
function store(key,value){try{localStorage.setItem(key,JSON.stringify(value))}catch{/* Storage can be blocked. */}}
function el(tag,text,className){const n=document.createElement(tag);if(text!=null)n.textContent=text;if(className)n.className=className;return n}
function svg(tag,attributes,text){const n=document.createElementNS(SVG,tag);for(const [k,v] of Object.entries(attributes))n.setAttribute(k,v);if(text!=null)n.textContent=text;return n}
async function api(path){
 const response=await fetch(path);
 let data;try{data=await response.json()}catch{throw Error('The app returned an invalid response (HTTP '+response.status+')')}
 if(!response.ok)throw Error(data.error||'HTTP '+response.status);
 return data;
}
const num=v=>typeof v==='number'&&Number.isFinite(v);
function fmt(v,digits=1,unit=''){return num(v)?Number(v.toFixed(digits)).toLocaleString('en-GB',{maximumFractionDigits:digits})+(unit?' '+unit:''):'—'}
function rate(v){return fmt(v,v>=10?0:v>=1?1:v>=.1?2:3)}
function pct(v,digits=0){return num(v)?fmt(v,digits)+'%':'—'}
function count(n,word){return `${Number(n).toLocaleString('en-GB')} ${word}${n===1?'':'s'}`}
function stamp(ms){return new Date(ms).toLocaleString('en-GB',{dateStyle:'medium',timeStyle:'short'})}
function day(ms){return new Date(ms).toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'})}
function month(ms){return new Date(ms).toLocaleDateString('en-GB',{month:'short',year:'numeric'})}
function duration(days){
 if(!num(days))return '—';
 if(days>3650)return 'More than 10 years';
 if(days<1)return count(Math.max(1,Math.round(days*24)),'hour');
 if(days<60)return count(Math.round(days),'day');
 if(days<730)return count(Math.round(days/30.44),'month');
 return fmt(days/365.25,1)+' years';
}
function visible(){return panel.isConnected&&!document.hidden&&!panel.closest('[hidden]')}
function heading(parent,tag,text,entry){const h=el(tag,text);parent.append(h);help.heading(h,entry);return h}
function field(label,node,...explanation){
 const wrap=el('div',null,'help-field'),head=el('div',null,'field-heading'),caption=el('label',label);
 node.id='battery-'+label.toLowerCase().replace(/[^a-z]+/g,'-').replace(/-$/,'');
 caption.htmlFor=node.id;head.append(caption,help.button([label,...explanation]));wrap.append(head,node);return wrap;
}
function select(options,value){
 const s=el('select');
 for(const [v,label] of options){const o=el('option',label);o.value=v;s.append(o)}
 s.value=options.some(([v])=>String(v)===String(value))?String(value):String(options[0][0]);return s;
}

// Layout -------------------------------------------------------------------------------------

const section=el('section');panel.append(section);
heading(section,'h2','Battery',['Battery analysis','One row for each Matter device that runs on a battery. The chart shows its battery level over the selected period and the trend since the last battery change; the figures beside it are derived from that trend.','Battery history comes from Home Assistant: hourly long-term statistics, which it keeps indefinitely, and the latest recorded values. Nothing is sent to the devices.','Remaining time assumes the battery keeps draining at the trend rate. Battery levels are reported in coarse steps, so short or flat histories give rough estimates.','Samples sent counts the value changes of all the device’s entities that Home Assistant recorded in the period (a report with an unchanged value is not recorded), and the successful reads made by this app.']);
section.append(el('p','How fast is each battery draining, and how long will it last?','battery-question'));
const toolbar=el('div',null,'battery-toolbar');section.append(toolbar);
const search=el('input');search.type='search';search.placeholder='Name, area, model, or node';search.autocomplete='off';
const period=select([[7,'Last 7 days'],[30,'Last 30 days'],[90,'Last 90 days'],[365,'Last year']],stored('battery-days',30));
const sort=select(SORTS,stored('battery-sort','remaining'));
toolbar.append(
 field('Search',search,'Show only devices whose name, area, manufacturer, model, node number, or battery sensor contains this text.'),
 field('Period',period,'Time range of the charts, the trend, and the sample counts.','Long periods use hourly statistics (daily for a year), so a trend across a battery change starts after the change.'),
 field('Sort by',sort,'Order of the rows. Devices without an estimate are listed last when sorting by remaining time or drain.'));
const actions=el('div',null,'actions');toolbar.append(actions);
const refresh=el('button','Refresh');refresh.type='button';actions.append(refresh);
help.action(refresh,['Refresh','Read the battery history again from Home Assistant. Results are otherwise reused for up to a minute.','Nothing is sent to the devices.']);
const notice=el('p',null,'battery-notice');notice.setAttribute('role','status');
const summary=el('p',null,'battery-summary');summary.setAttribute('aria-live','polite');
const list=el('div',null,'battery-list');
section.append(notice,summary,list);
const tooltip=el('div',null,'plot-tooltip battery-tooltip');tooltip.hidden=true;document.body.append(tooltip);

// Loading ------------------------------------------------------------------------------------

async function load(force){
 const days=Number(period.value),request=++state.request;
 if(!state.data||state.data.days!==days)list.replaceChildren(el('p','Loading battery history…','battery-empty'));
 refresh.disabled=true;
 try{
  const data=await api(`api/thread/battery?days=${days}${force?'&refresh=1':''}`);
  if(request!==state.request)return;
  state.data=data;state.last=Date.now();notice.textContent='';render();
 }catch(error){
  if(request!==state.request)return;
  notice.textContent=error.message;state.last=Date.now();
  if(!state.data||state.data.days!==days){state.data=null;summary.textContent='';list.replaceChildren()}
 }finally{if(request===state.request)refresh.disabled=false}
}
refresh.addEventListener('click',()=>load(true));
period.addEventListener('change',()=>{store('battery-days',Number(period.value));load(false)});
sort.addEventListener('change',()=>{store('battery-sort',sort.value);render()});
search.addEventListener('input',render);
narrow.addEventListener('change',render);

// Rows ---------------------------------------------------------------------------------------

function matches(d,query){
 return !query||[d.name,d.area,d.manufacturer,d.model,d.entity_id,String(d.id),'node #'+d.id,'node '+d.id].some(v=>v!=null&&String(v).toLowerCase().includes(query));
}
function order(a,b){
 const key=sort.value,last=v=>num(v)?v:Infinity,name=(a.name||'').localeCompare(b.name||'');
 if(key==='remaining')return last(a.remaining_days)-last(b.remaining_days)||name;
 if(key==='drain')return last(-a.drain_per_day)-last(-b.drain_per_day)||name;
 if(key==='level')return last(a.level)-last(b.level)||name;
 return name;
}
function render(){
 const data=state.data;if(!data)return;
 hideTip();
 if(data.ha_error)notice.textContent=data.ha_error;
 const query=search.value.trim().toLowerCase(),all=data.devices,shown=all.filter(d=>matches(d,query)).sort(order);
 const soon=all.filter(d=>num(d.remaining_days)&&d.remaining_days<SOON_DAYS).length;
 summary.textContent=[count(all.length,'battery-powered device'),query?`${shown.length} shown`:null,
  soon?`${soon} with less than ${SOON_DAYS} days left`:null,`History until ${stamp(data.now_ms)}`].filter(Boolean).join(' · ');
 list.replaceChildren(...(shown.length?shown.map(row):[el('p',all.length?'No device matches the search.':'No battery-powered Matter devices were found.','battery-empty')]));
}
function row(d){
 const article=el('article',null,'battery-row'),head=el('header',null,'battery-row-head'),body=el('div',null,'battery-row-body');
 const product=[d.manufacturer,d.model].filter(Boolean).join(' ');
 head.append(el('h3',d.name||'Node #'+d.id),el('span',[d.area,product,'Node #'+d.id].filter(Boolean).join(' · '),'battery-meta'));
 body.append(chart(d),stats(d));
 article.append(head,body);
 return article;
}
function stat(box,label,value,details,badge){
 const wrap=el('div',null,'battery-stat'),dd=el('dd');
 if(badge){const b=el('span',null,'battery-badge '+badge[0]);b.append(el('span',badge[0]==='ok'?'✓':'!','battery-icon'),badge[1]);dd.append(b)}
 dd.append(el('span',value,'battery-value'));
 for(const line of details.filter(Boolean))dd.append(el('small',line));
 wrap.append(el('dt',label),dd);box.append(wrap);
}
function stats(d){
 const box=el('dl',null,'battery-stats'),s=d.samples||{},data=state.data;
 const volts=d.voltage&&d.voltage.value!=null&&!['unknown','unavailable'].includes(d.voltage.value)?`${d.voltage.value} ${d.voltage.unit||''}`.trim():null;
 stat(box,'Battery now',pct(d.level),[volts,num(d.level)?'From '+d.source:'Not reported']);
 const drain=d.drain_per_day;
 const fit=num(drain)?`Trend: ${count(d.fit_points,'value')} · ${fmt(d.span_days,d.span_days<10?1:0)} days${num(d.r2)?' · R² '+fmt(d.r2,2):''}`:null;
 stat(box,'Drain',num(drain)&&drain>0?rate(drain)+' % per day':num(drain)?'No measurable drain':'—',
  num(drain)&&drain>0?[`${rate(drain*7)} % per week · ${rate(drain*30.44)} % per month`,fit]
  :num(drain)?['The level did not fall in this period.',fit]:[d.status]);
 if(d.status==='Estimated'){
  const left=d.remaining_days;
  stat(box,'Remaining',left>3650?duration(left):'About '+duration(left),
   [left>3650?'At the current drain rate':`Empty around ${left<60?day(d.empty_at):month(d.empty_at)}`,d.confidence==='low'?'Low confidence':null],
   left<SOON_DAYS?['warn','Replace soon']:d.confidence==='low'?['warn','Rough estimate']:null);
 }else stat(box,'Remaining','No estimate',[d.status]);
 const since=num(s.ha_since_ms)&&s.ha_since_ms-data.start_ms>86400000?`Home Assistant history starts ${day(s.ha_since_ms)}`:null;
 stat(box,'Samples sent',s.ha_changes==null?'—':count(s.ha_changes,'report'),[
  s.ha_changes==null?'Not in Home Assistant':'Value changes in Home Assistant',`${count(s.app_reads,'successful read')} by this app`,since]);
 const notes=[...(d.replaced_at?[`New battery or recharge on ${day(d.replaced_at)}; the trend starts there.`]:[]),...(d.notes||[])];
 if(notes.length){const list=el('ul',null,'battery-notes');for(const n of notes)list.append(el('li',n));box.append(list)}
 return box;
}

// Chart --------------------------------------------------------------------------------------

function domain(lo,hi,count){
 const raw=(hi-lo)/count||1,magnitude=10**Math.floor(Math.log10(raw)),step=[1,2,2.5,5,10].find(s=>s*magnitude>=raw)*magnitude;
 const min=Math.floor(lo/step)*step,max=Math.ceil(hi/step)*step,ticks=[];
 for(let v=min;v<=max+step*1e-9;v+=step)ticks.push(Number(v.toFixed(10)));
 return {min,max,ticks};
}
function showTip(lines,x,y){
 tooltip.textContent=lines.join('\n');tooltip.hidden=false;
 const box=tooltip.getBoundingClientRect();
 tooltip.style.left=Math.max(8,Math.min(x+14+box.width>innerWidth-8?x-box.width-14:x+14,innerWidth-box.width-8))+'px';
 tooltip.style.top=Math.max(8,Math.min(y+14+box.height>innerHeight-8?y-box.height-14:y+14,innerHeight-box.height-8))+'px';
}
function hideTip(){tooltip.hidden=true}
addEventListener('scroll',hideTip,{passive:true});
/* Battery level as a step line (a level holds until the next reported value) with the trend dashed. */
function chart(d){
 const figure=el('figure',null,'battery-chart'),points=d.points||[],data=state.data;
 if(points.length<2){
  figure.append(el('p','No battery history to draw for this period.','battery-empty battery-nochart'));
  return figure;
 }
 const small=narrow.matches,W=small?360:640,H=small?200:190,L=42,R=48,T=22,B=26,labels=small?2:4,x0=data.start_ms,x1=data.now_ms;
 const trend=d.trend&&num(d.drain_per_day)?d.trend:null;
 const values=[...points.map(p=>p[1]),...(trend?[trend.start,trend.end]:[])].map(v=>Math.min(100,Math.max(0,v)));
 let lo=Math.min(...values),hi=Math.max(...values);
 const extra=Math.max(0,20-(hi-lo))/2;lo-=extra;hi+=extra;   // At least 20 points of range, so steps do not look dramatic.
 if(lo<0){hi-=lo;lo=0}if(hi>100){lo=Math.max(0,lo-(hi-100));hi=100}
 const y=domain(lo,hi,4);
 const X=v=>L+(Math.min(x1,Math.max(x0,v))-x0)/(x1-x0)*(W-L-R),Y=v=>T+(1-(Math.min(y.max,Math.max(y.min,v))-y.min)/(y.max-y.min))*(H-T-B);
 const first=points[0][1],latest=points[points.length-1][1];
 const s=svg('svg',{viewBox:`0 0 ${W} ${H}`,role:'img',tabindex:0,
  'aria-label':`Battery level of ${d.name||'node '+d.id}: ${pct(first,1)} at the start, ${pct(latest,1)} now`+(trend?`, trend ${fmt(-d.drain_per_day,2)} percentage points per day`:'')+'. Use the arrow keys to read values.'});
 for(const t of y.ticks)s.append(svg('line',{x1:L,x2:W-R,y1:Y(t),y2:Y(t),class:'grid'}),svg('text',{x:L-6,y:Y(t)+4,'text-anchor':'end',class:'axis'},fmt(t,1)+'%'));
 const spanDays=(x1-x0)/86400000;
 for(let i=0;i<=labels;i++){
  const t=x0+(x1-x0)*i/labels;
  s.append(svg('text',{x:X(t),y:H-B+17,'text-anchor':i?i===labels?'end':'middle':'start',class:'axis'},
   i===labels?'Now':new Date(t).toLocaleDateString('en-GB',spanDays>200?{month:'short',year:'2-digit'}:{day:'numeric',month:'short'})));
 }
 if(d.replaced_at&&d.replaced_at>x0){
  const at=X(d.replaced_at),left=at>W-R-70;  // The label sits above the plot, on the side with room.
  s.append(svg('line',{x1:at,x2:at,y1:T-14,y2:H-B,class:'replaced'}),
   svg('text',{x:left?at-4:at+4,y:T-6,'text-anchor':left?'end':'start',class:'axis'},'New battery'));
 }
 let path='';
 points.forEach(([t,v],i)=>{path+=i?` H${X(t).toFixed(1)} V${Y(v).toFixed(1)}`:`M${X(t).toFixed(1)} ${Y(v).toFixed(1)}`});
 s.append(svg('path',{d:path,class:'level'}));
 const trendAt=t=>trend.start+(trend.end-trend.start)*(t-trend.start_ms)/((trend.end_ms-trend.start_ms)||1);
 if(trend){
  s.append(svg('line',{x1:X(trend.start_ms),y1:Y(trend.start),x2:X(trend.end_ms),y2:Y(trend.end),class:'trend'}),
   svg('text',{x:W-R+6,y:Y(trend.end)+4,class:'trend-label'},'Trend'));
 }
 s.append(svg('circle',{cx:X(points[points.length-1][0]),cy:Y(latest),r:4,class:'dot'}));
 const rule=svg('line',{y1:T,y2:H-B,class:'rule',visibility:'hidden'}),focus=svg('circle',{r:4,class:'focus',visibility:'hidden'});
 const overlay=svg('rect',{x:L,y:T,width:W-L-R,height:H-T-B,class:'overlay'});
 s.append(rule,focus,overlay);
 let index=points.length-1;
 function lines(i){
  const [t,v]=points[i],out=[stamp(t),`Battery ${pct(v,1)}`];
  if(trend&&t>=trend.start_ms)out.push(`Trend ${pct(trendAt(t),1)}`);
  return out;
 }
 function mark(i,clientX,clientY){
  index=i;const [t,v]=points[i];
  rule.setAttribute('x1',X(t));rule.setAttribute('x2',X(t));focus.setAttribute('cx',X(t));focus.setAttribute('cy',Y(v));
  rule.setAttribute('visibility','visible');focus.setAttribute('visibility','visible');
  if(clientX==null){const r=focus.getBoundingClientRect();clientX=r.right;clientY=r.top}
  showTip(lines(i),clientX,clientY);
 }
 function unmark(){rule.setAttribute('visibility','hidden');focus.setAttribute('visibility','hidden');hideTip()}
 function nearest(clientX){
  const box=s.getBoundingClientRect(),t=x0+((clientX-box.left)/box.width*W-L)/(W-L-R)*(x1-x0);
  let a=0,b=points.length-1;
  while(b-a>1){const m=(a+b)>>1;if(points[m][0]<t)a=m;else b=m}
  return Math.abs(points[a][0]-t)<=Math.abs(points[b][0]-t)?a:b;
 }
 overlay.addEventListener('pointermove',e=>mark(nearest(e.clientX),e.clientX,e.clientY));
 overlay.addEventListener('pointerdown',e=>mark(nearest(e.clientX),e.clientX,e.clientY));
 overlay.addEventListener('pointerleave',unmark);
 s.addEventListener('focus',()=>mark(index));
 s.addEventListener('blur',unmark);
 s.addEventListener('keydown',e=>{
  const next={ArrowLeft:index-1,ArrowRight:index+1,Home:0,End:points.length-1,PageUp:index-10,PageDown:index+10}[e.key];
  if(next===undefined)return;
  e.preventDefault();mark(Math.max(0,Math.min(points.length-1,next)));
 });
 figure.append(s);
 return figure;
}

// Load when the tab becomes visible, then every five minutes while it stays visible ------------

function tick(){
 const now=visible();
 if(now&&(!state.wasVisible&&Date.now()-state.last>60000||Date.now()-state.last>300000))load(false);
 state.wasVisible=now;
}
setInterval(tick,1500);
tick();
})();
