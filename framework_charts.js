/* Dependency-free canvas charts: exact hover, adaptive axes, zoom/pan, comparisons. */
(()=>{
'use strict';
let disposers=[],dragging=false,hovering=false;const colors=['#00bcd4','#ffb74d','#81c784','#ce93d8','#ff8a80','#90caf9','#aed581','#f48fb1'];
const tooltip=document.createElement('div');tooltip.className='plot-tooltip';tooltip.hidden=true;document.body.append(tooltip);
function element(tag,text){const n=document.createElement(tag);if(text!=null)n.textContent=text;return n}
function palette(){const s=getComputedStyle(document.documentElement);return {text:s.getPropertyValue('--app-text').trim()||'#ddd',secondary:s.getPropertyValue('--app-secondary').trim()||'#999',border:s.getPropertyValue('--app-border').trim()||'#333',surface:s.getPropertyValue('--app-surface').trim()||'#222'}}
function valueText(v){return v==null?'N/A':String(Number(Number(v).toFixed(4)))}
function timeText(v,span){return new Date(v).toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit',...(span<120000?{second:'2-digit'}:{}),...(span<2000?{fractionalSecondDigits:3}:{}),hour12:false})}
function canvas(parent,label){
 const c=element('canvas');c.height=260;c.style.height='260px';c.tabIndex=0;c.setAttribute('role','img');c.setAttribute('aria-label',label+'. Hover or tap for exact values; use arrow keys when focused.');parent.append(c);
 return c;
}
function context(c){
 const width=Math.max(200,c.clientWidth),height=260,d=window.devicePixelRatio||1;
 c.width=width*d;c.height=height*d;const ctx=c.getContext('2d');ctx.scale(d,d);ctx.font='12px Arial';
 return {ctx,width,height,left:65,right:width-20,top:18,bottom:213,p:palette()};
}
function range(values){
 const v=values.filter(Number.isFinite);if(!v.length)return [0,1];
 let lo=Infinity,hi=-Infinity;for(const value of v){lo=Math.min(lo,value);hi=Math.max(hi,value)}let pad=(hi-lo)*.12||Math.max(Math.abs(lo)*.02,.1);lo-=pad;hi+=pad;return [lo,hi];
}
function axes(b,xmin,xmax,ymin,ymax,unit,time=true){
 const {ctx,left,right,top,bottom,p}=b;ctx.strokeStyle=p.border;ctx.fillStyle=p.secondary;ctx.lineWidth=1;
 for(let i=0;i<=4;i++){
  const y=top+(bottom-top)*i/4;ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke();ctx.textAlign='right';ctx.fillText(valueText(ymax-(ymax-ymin)*i/4),left-9,y+4);
 }
 const ticks=Math.max(2,Math.min(6,Math.floor((right-left)/110)));
 ctx.textAlign='center';
 for(let i=0;i<ticks;i++){
  const v=xmin+(xmax-xmin)*i/(ticks-1),x=left+(right-left)*i/(ticks-1);
  ctx.fillText(time?timeText(v,xmax-xmin):valueText(v),x,bottom+23);
 }
 ctx.fillText(time?'Local acquisition time':'Read sequence',(left+right)/2,bottom+44);ctx.textAlign='left';ctx.fillText(unit||'',4,12);
}
function tooltipAt(event,lines){
 tooltip.textContent=lines.join('\n');tooltip.hidden=false;
 const rect=tooltip.getBoundingClientRect();tooltip.style.left=Math.max(8,Math.min(innerWidth-rect.width-8,event.clientX+14))+'px';
 tooltip.style.top=Math.max(8,Math.min(innerHeight-rect.height-8,event.clientY+12))+'px';
}
function series(parent,options){
 const {key,rows,devices,unit,events,view}=options,time=options.time!==false;
 const records=rows.filter(r=>!r.warmup),all=new Map();
 for(const d of devices){
  const deviceRows=records.filter(r=>r.node_id===d.id);
  const links=options.link||!options.value&&['last_rssi','average_rssi','link_quality_in','frame_error_rate'].includes(key)?[...new Set(deviceRows.flatMap(r=>r.neighbors.map(n=>n.neighbor)))]:[null];
  for(const neighbor of links){
   const label=d.name+' (#'+d.id+')'+(neighbor?' | neighbor '+neighbor:'');
   const relevantRows=neighbor?deviceRows.filter(r=>r.neighbors.length||r.requested_paths?.some(p=>p.endsWith('/53/7'))):deviceRows;
   const points=relevantRows.map(r=>{
    let value=null;
    if(r.ok){
     if(neighbor)value=r.neighbors.find(n=>n.neighbor===neighbor)?.[options.link||(key==='link_quality_in'?'lqi':key)]??null;
     else if(options.value)value=options.value(r);
     else if(key==='read_duration')value=r.source==='remote_read'?r.elapsed_ms:null;
     else if(key==='actual_interval')value=r.actual_interval_s;
     else if(key==='scheduling_delay')value=r.scheduling_delay_ms;
     else if(key==='success_rate')value=null;
    }
    return {x:time?Date.parse(r.timestamp):r.sequence,y:value,row:r};
   });
   if(key==='success_rate'){
    let n=0,ok=0;for(const point of points){if(point.row.source==='remote_read'){n++;ok+=point.row.ok?1:0;point.y=100*ok/n}}
   }
   all.set(label,points);
  }
 }
 const c=canvas(parent,key),legend=element('p');legend.className='chart-legend';parent.append(legend);
 let b,visible=[],hover=0;
 const draw=()=>{
  b=context(c);
  const xs=records.map(r=>time?Date.parse(r.timestamp):r.sequence);
  const max=xs.length?Math.max(...xs):time?Date.now():1,min=xs.length?Math.min(...xs):max-1;
  const base=time?options.window*1000:Math.max(1,max-min),span=Math.max(time?100:1,base/view.scale);
  const xmax=max-view.offset*(time?1000:1),xmin=Math.max(min,xmax-span);
  const x0=xmax===xmin?xmin-1:xmin,x1=xmax===xmin?xmax+1:xmax;
  visible=[...all].map(([label,points],i)=>({label,points:points.filter(p=>p.x>=x0&&p.x<=x1),color:colors[i%colors.length]}));
  const [ymin,ymax]=range(visible.flatMap(s=>s.points.map(p=>p.y)));
  axes(b,x0,x1,ymin,ymax,unit,time);
  b.x0=x0;b.x1=x1;b.ymin=ymin;b.ymax=ymax;
  const xx=x=>b.left+(b.right-b.left)*(x-x0)/(x1-x0),yy=y=>b.bottom-(b.bottom-b.top)*(y-ymin)/(ymax-ymin);
  b.ctx.save();b.ctx.beginPath();b.ctx.rect(b.left,b.top,b.right-b.left,b.bottom-b.top);b.ctx.clip();
  for(const s of visible){
   b.ctx.strokeStyle=s.color;b.ctx.fillStyle=s.color;b.ctx.lineWidth=1.5;b.ctx.beginPath();let gap=true;
   for(const p of s.points){
    if(!Number.isFinite(p.y)){gap=true;continue}
    const x=xx(p.x),y=yy(p.y);if(gap)b.ctx.moveTo(x,y);else b.ctx.lineTo(x,y);gap=false;
   }
   b.ctx.stroke();
   for(const p of s.points)if(Number.isFinite(p.y)){b.ctx.beginPath();b.ctx.arc(xx(p.x),yy(p.y),2.3,0,Math.PI*2);b.ctx.fill()}
   if(options.rolling){
    b.ctx.setLineDash([5,4]);b.ctx.globalAlpha=.6;b.ctx.beginPath();const recent=[];let drawing=false;
    for(const p of s.points){
     if(!Number.isFinite(p.y)){drawing=false;continue}
     recent.push(p.y);if(recent.length>options.rollingWindow)recent.shift();
     const mean=recent.reduce((a,v)=>a+v,0)/recent.length,x=xx(p.x),y=yy(mean);
     if(drawing)b.ctx.lineTo(x,y);else b.ctx.moveTo(x,y);drawing=true;
    }
    b.ctx.stroke();b.ctx.setLineDash([]);b.ctx.globalAlpha=1;
   }
  }
  if(time)for(const e of events||[]){
   if(!['manual','conditions'].includes(e.kind))continue;const x=xx(Date.parse(e.timestamp));
   b.ctx.strokeStyle=b.p.secondary;b.ctx.setLineDash([3,5]);b.ctx.beginPath();b.ctx.moveTo(x,b.top);b.ctx.lineTo(x,b.bottom);b.ctx.stroke();b.ctx.setLineDash([]);
  }
  b.ctx.restore();legend.replaceChildren();
  for(const s of visible){const label=element('span',s.label);label.style.color=s.color;legend.append(label)}
  if(!visible.some(s=>s.points.some(p=>Number.isFinite(p.y)))){b.ctx.fillStyle=b.p.secondary;b.ctx.fillText('N/A - no valid samples in this window',b.left+10,b.top+30)}
 };
 function inspect(event,index=null){
  if(!b)return;hovering=true;
  const rect=c.getBoundingClientRect(),target=b.x0+(event.clientX-rect.left-b.left)/(b.right-b.left)*(b.x1-b.x0);
  const candidates=visible.flatMap(s=>s.points.map(p=>({...p,label:s.label}))).sort((a,z)=>a.x-z.x);
  if(!candidates.length)return;
  let point=index==null?candidates.reduce((best,p)=>Math.abs(p.x-target)<Math.abs(best.x-target)?p:best):candidates[Math.max(0,Math.min(index,candidates.length-1))];
  hover=candidates.indexOf(point);
  tooltipAt(event,[point.label,new Date(point.row.timestamp).toLocaleString('en-GB'),new Date(point.row.timestamp).toISOString(),'Read '+point.row.sequence+' | '+valueText(point.y)+(unit?' '+unit:''),'Source: '+point.row.source+' | Freshness: '+point.row.freshness,...(point.row.error?[point.row.error]:[])]);
 }
 c.addEventListener('pointermove',event=>{if(dragging&&c.hasPointerCapture(event.pointerId))return;inspect(event)});
 c.addEventListener('pointerleave',()=>{hovering=false;tooltip.hidden=true});
 c.addEventListener('blur',()=>{hovering=false;tooltip.hidden=true});
 c.addEventListener('pointerdown',event=>{dragging=true;c.setPointerCapture(event.pointerId);c.dataset.dragStart=event.clientX;c.dataset.offsetStart=view.offset;inspect(event)});
 c.addEventListener('pointerup',event=>{
  if(!dragging)return;const delta=event.clientX-Number(c.dataset.dragStart);
  view.offset=Math.max(0,Number(c.dataset.offsetStart)+delta/(b.right-b.left)*(b.x1-b.x0)/(time?1000:1));
  dragging=false;c.releasePointerCapture(event.pointerId);draw();
 });
 c.addEventListener('lostpointercapture',()=>{dragging=false});
 c.addEventListener('wheel',event=>{event.preventDefault();view.scale=Math.max(.1,Math.min(100,view.scale*(event.deltaY<0?1.25:.8)));draw()},{passive:false});
 c.addEventListener('keydown',event=>{
  if(event.key==='Escape'){hovering=false;tooltip.hidden=true;return}
  if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;event.preventDefault();
  const rect=c.getBoundingClientRect();if(event.key==='Home')hover=0;else if(event.key==='End')hover=Infinity;else hover+=event.key==='ArrowRight'?1:-1;
  inspect({clientX:rect.left+100,clientY:rect.top+50},hover);
 });
 const tools=element('div');tools.className='chart-tools';parent.insertBefore(tools,c);
 for(const [label,fn] of [['Zoom in',()=>{view.scale=Math.min(100,view.scale*1.5)}],['Zoom out',()=>{view.scale=Math.max(.1,view.scale/1.5)}],['Live window',()=>{view.scale=1;view.offset=0}]]){
  const button=element('button',label);button.onclick=()=>{fn();draw()};tools.append(button);window.AppHelp.action(button,[label,'Adjust the visible chart range. Acquisition and stored data are unchanged.']);
 }
 draw();const observer=new ResizeObserver(draw);observer.observe(c);(options.disposers||disposers).push(()=>observer.disconnect());
}
function distribution(parent,{kind,rows,devices,cdf}){
 const c=canvas(parent,cdf?'Latency CDF':kind+' histogram');const b=context(c),sets=[];
 for(const d of devices){
  const values=rows.filter(r=>r.node_id===d.id&&!r.warmup&&r.ok).flatMap(r=>kind==='latency'?(r.source==='remote_read'?[r.elapsed_ms]:[]):r.neighbors.map(n=>n.last_rssi)).filter(Number.isFinite).sort((a,z)=>a-z);
  if(values.length)sets.push({d,values});
 }
 const all=sets.flatMap(s=>s.values),[xmin,xmax]=range(all);
 if(!all.length){b.ctx.fillStyle=b.p.secondary;b.ctx.fillText('N/A - no valid observations',b.left,b.top+30);return}
 const bins=12,width=(xmax-xmin)/bins;
 const counts=sets.map(s=>{const out=Array(bins).fill(0);for(const v of s.values)out[Math.min(bins-1,Math.max(0,Math.floor((v-xmin)/width)))]++;return out});
 const ymax=cdf?100:Math.max(1,...counts.flat());axes(b,xmin,xmax,0,ymax,cdf?'%':'samples',false);
 // Numeric X axis overrides the read-sequence caption.
 b.ctx.fillStyle=b.p.surface;b.ctx.fillRect(b.left,b.bottom+28,b.right-b.left,25);b.ctx.fillStyle=b.p.secondary;b.ctx.textAlign='center';b.ctx.fillText(kind==='latency'?'Successful remote read duration (ms)':'Last RSSI (dBm)',(b.left+b.right)/2,b.bottom+44);
 const hits=[];
 sets.forEach((s,i)=>{
  b.ctx.strokeStyle=colors[i%colors.length];b.ctx.fillStyle=colors[i%colors.length];b.ctx.globalAlpha=cdf?1:.45;
  if(cdf){b.ctx.beginPath();s.values.forEach((v,j)=>{const x=b.left+(v-xmin)/(xmax-xmin)*(b.right-b.left),y=b.bottom-(j+1)/s.values.length*(b.bottom-b.top);if(!j)b.ctx.moveTo(x,y);else b.ctx.lineTo(x,y);hits.push({x,y,text:s.d.name+' | '+valueText(v)+' ms | '+valueText(100*(j+1)/s.values.length)+'%'})});b.ctx.stroke()}
  else counts[i].forEach((n,j)=>{const x=b.left+j/bins*(b.right-b.left),y=b.bottom-n/ymax*(b.bottom-b.top);b.ctx.fillRect(x,y,(b.right-b.left)/bins-2,b.bottom-y);hits.push({x:x+(b.right-b.left)/bins/2,y,text:s.d.name+' | '+valueText(xmin+j*width)+' to '+valueText(xmin+(j+1)*width)+' | '+n+' observations'})});
  b.ctx.globalAlpha=1;
 });
 c.onpointermove=event=>{hovering=true;const rect=c.getBoundingClientRect(),x=event.clientX-rect.left,y=event.clientY-rect.top;const h=hits.reduce((best,h)=>Math.hypot(h.x-x,h.y-y)<Math.hypot(best.x-x,best.y-y)?h:best);tooltipAt(event,[h.text,'Current live buffer; warm-up excluded'])};
 c.onpointerleave=()=>{hovering=false;tooltip.hidden=true};c.onblur=()=>{hovering=false;tooltip.hidden=true};
 const legend=element('p');legend.className='chart-legend';sets.forEach((s,i)=>{const n=element('span',s.d.name+' (n='+s.values.length+')');n.style.color=colors[i%colors.length];legend.append(n)});parent.append(legend);
}
function timeline(parent,rows,devices,threshold){
 const timeline=element('div');timeline.className='connectivity-timeline';parent.append(timeline);
 for(const d of devices){
  const label=element('p',d.name+' (#'+d.id+')'),track=element('div');track.className='timeline-track';parent.append(label,track);
  let failed=0;const points=rows.filter(r=>r.node_id===d.id&&r.source==='remote_read'&&!r.warmup);
  for(const r of points){
   failed=r.ok?0:failed+1;const point=element('button');point.type='button';point.className=r.ok?'ok':failed>=threshold?'outage':'failed';
   const description=new Date(r.timestamp).toLocaleString('en-GB')+' | '+(r.ok?'Successful read':failed>=threshold?'Observed outage':'Failed read below threshold')+' | Node #'+d.id;
   point.title=description;point.setAttribute('aria-label',description);point.onclick=()=>tooltipAt({clientX:point.getBoundingClientRect().left,clientY:point.getBoundingClientRect().top},[description,r.error||'']);track.append(point);
  }
  if(!points.length)track.append(element('small','N/A - no remote requests'));
 }
 parent.append(element('small','Green: success | amber: failed request | red: outage threshold met. Each segment represents a request, not equal elapsed time.'));
}
function topology(parent,rows,devices){
 const nodes=new Map(),edges=[],mapping=new Map();
 for(const d of devices){
  const reported=rows.filter(r=>r.node_id===d.id&&r.values.extended_address!=null).at(-1)?.values.extended_address||d.thread_extended_address;
  if(reported!=null)mapping.set(String(reported),'node:'+d.id);
 }
 for(const d of devices){nodes.set('node:'+d.id,{id:'node:'+d.id,label:d.name+' (#'+d.id+')'});
  const recent=rows.filter(r=>r.node_id===d.id&&r.ok&&r.neighbors.length).at(-1);
  for(const n of recent?.neighbors||[]){
   const target=mapping.get(n.neighbor)||'address:'+n.neighbor;if(!nodes.has(target))nodes.set(target,{id:target,label:target.startsWith('node:')?devices.find(d=>'node:'+d.id===target)?.name:'Thread '+n.neighbor});edges.push({from:'node:'+d.id,to:target,description:'Reported neighbor | RSSI '+(n.last_rssi??'N/A')+' dBm | quality '+(n.lqi??'N/A')+'/3'});
  }
 }
 if(!edges.length){parent.append(element('p','N/A - no reported neighbor links.'));return}
 // Deliberately keep unknown addresses separate from Matter node IDs.
 const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox','0 0 900 '+Math.max(240,nodes.size*50));svg.classList.add('topology');
 const positions=new Map(),left=[...nodes.values()].filter(n=>n.id.startsWith('node:')),right=[...nodes.values()].filter(n=>n.id.startsWith('address:'));
 for(const [items,x] of [[left,200],[right,640]])items.forEach((n,i)=>positions.set(n.id,{x,y:45+i*65}));
 for(const edge of edges){
  const a=positions.get(edge.from),z=positions.get(edge.to),line=document.createElementNS(ns,'line');for(const [k,v] of Object.entries({x1:a.x,y1:a.y,x2:z.x,y2:z.y}))line.setAttribute(k,v);
  const title=document.createElementNS(ns,'title');title.textContent=edge.description;line.append(title);svg.append(line);
 }
 for(const n of nodes.values()){
  const p=positions.get(n.id),circle=document.createElementNS(ns,'circle'),text=document.createElementNS(ns,'text');
  circle.setAttribute('cx',p.x);circle.setAttribute('cy',p.y);circle.setAttribute('r',7);
  text.setAttribute('x',p.x);text.setAttribute('y',p.y+23);text.setAttribute('text-anchor','middle');text.textContent=n.label;svg.append(circle,text);
 }
 parent.append(svg);
}
window.FrameworkCharts={series,distribution,timeline,topology,get interacting(){return dragging||hovering},destroyAll(){hovering=false;for(const dispose of disposers)dispose();disposers=[];tooltip.hidden=true}};
})();
