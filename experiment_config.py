"""Versioned configuration, metric definitions, capability detection."""
import copy, json, math, os, re, tempfile
from pathlib import Path
VERSION = '0.0.1'
SCHEMA_VERSION = 1
GROUPS = {'radio':'Radio Performance','reliability':'Communication Reliability','timing':'Timing Performance',
          'thread':'Thread Network Stability','icd':'ICD and Sleep Management'}
METRICS = {}
def metric(key, label, unit, group, attribute=None, explanation='', kind='measured'):
    METRICS[key] = dict(id=key,label=label,unit=unit,group=group,attribute=attribute,
                        explanation=explanation,kind=kind)
for key,label,unit in [
 ('last_rssi','Last RSSI','dBm'),('average_rssi','Device average RSSI','dBm'),
 ('minimum_rssi','Minimum observed RSSI','dBm'),('maximum_rssi','Maximum observed RSSI','dBm'),
 ('rssi_std','Observed RSSI standard deviation','dB'),('link_quality_in','Thread link quality in','0-3'),
 ('link_quality_out','Thread link quality out','0-3'),('frame_error_rate','Neighbor MAC frame error rate','%')]:
    metric(key,label,unit,'radio',7 if key!='link_quality_out' else 8,
           'Per reported neighbor; no direct Border Router link is assumed. Observed statistics describe sampled reports, not every received frame.',
           'derived' if key in ('minimum_rssi','maximum_rssi','rssi_std') else 'measured')
for key,label,unit,why in [
 ('link_margin','Link margin','dB','Requires per-link OpenThread diagnostics exposing link margin.'),
 ('noise_floor','Noise floor','dBm','Requires radio noise-floor instrumentation.'),
 ('snr','Signal-to-noise ratio','dB','Requires contemporaneous signal and noise measurements for the same receiver.'),
 ('raw_lqi','Raw IEEE 802.15.4 LQI','LQI','Matter Thread neighbor lqi is link quality 0-3, not raw PHY LQI. Requires driver instrumentation.'),
 ('channel_occupancy','Channel occupancy','%','Requires channel monitor or spectrum instrumentation.'),
 ('pdr','Packet delivery ratio','%','Requires matched packet-level transmission/reception counters at both endpoints.'),
 ('parent_id','Parent identifier','','Requires an explicit parent relationship; a neighbor entry alone does not establish a parent.'),
 ('parent_rssi','Parent RSSI','dBm','Requires a reliable parent identifier mapping.'),
 ('hop_count','Hop count','hops','Requires per-device route instrumentation.'),
 ('reattach_duration','Reattach duration','ms','Requires timestamped Thread attach events.'),
 ('processing_duration','Independent remote processing duration','ms','Requires device-side timestamps or tracing.'),
 ('checkin_interval','Observed check-in interval','s','Requires a timestamped ICD check-in event stream.'),
 ('wake_frequency','Wake-up frequency','Hz','Requires device wake events or power instrumentation.'),
 ('wake_latency','Wake-up latency','ms','Requires synchronized wake and request timestamps.'),
 ('duty_cycle','Active duty cycle','%','Requires a measured radio-active timeline or power instrumentation.'),
 ('estimated_sleep','Estimated sleep duration','s','ICD advertised durations do not prove actual radio sleep intervals.')]:
    group='radio' if key in ('link_margin','noise_floor','snr','raw_lqi','channel_occupancy') else 'reliability' if key=='pdr' else 'timing' if key=='processing_duration' else 'thread' if key in ('parent_id','parent_rssi','hop_count','reattach_duration') else 'icd'
    metric(key,label,unit,group,explanation=why)
for key,label,unit in [
 ('requests','Total requests','requests'),('successful','Successful requests','requests'),('failed','Failed requests','requests'),
 ('success_rate','Request success rate','%'),('failure_rate','Request failure rate','%'),('timeout_rate','Timeout rate','%'),
 ('consecutive_failures','Consecutive failures','requests'),('max_consecutive_failures','Maximum consecutive failures','requests'),
 ('availability','Observed application availability','%'),('disconnections','Disconnection count','outages'),
 ('maximum_outage','Maximum observed outage','s'),('total_outage','Total observed outage','s'),('recovery_time','Last observed recovery time','s')]:
    metric(key,label,unit,'reliability',explanation='Derived from application requests and the configured failure threshold. Availability is the fraction of observations classified available; outage durations are bounded by observation times. This is not radio packet delivery ratio.',kind='derived')
for key,label,unit in [
 ('read_duration','Successful remote read duration','ms'),('mean_latency','Mean successful read duration','ms'),
 ('median_latency','Median successful read duration / P50','ms'),('min_latency','Minimum successful read duration','ms'),
 ('max_latency','Maximum successful read duration','ms'),('p90','P90 successful read duration','ms'),
 ('p95','P95 successful read duration','ms'),('p99','P99 successful read duration','ms'),
 ('latency_std','Read duration standard deviation','ms'),('jitter','Mean absolute successive duration difference','ms'),
 ('actual_interval','Actual achieved sampling interval','s'),('scheduling_delay','Scheduling delay','ms'),
 ('reconnection_time','Observed application reconnection time','s')]:
    metric(key,label,unit,'timing',explanation='End-to-end Matter Server request duration measured with a monotonic clock, including connection and controller work. It is not radio-only RTT. Cache retrievals are excluded from remote-read latency.',kind='derived')
for key,label,unit,attr in [
 ('role','Device role','',1),('parent_changes','Device parent-change counter','changes',21),
 ('route_cost','Reported route costs','',8),('neighbor_age','Neighbor age','s',7),('child_age','Reported child age','s',7),
 ('partition_id','Partition ID','',9),('partition_changes','Device partition-change counter','changes',19),
 ('attach_attempts','Attach attempt counter','attempts',18),('rloc16','RLOC16','',64),('extended_address','Thread extended address','',63),
 ('channel','Thread channel','',0),('neighbor_table','Neighbor table','',7),('child_table','Reported children','',7),
 ('router_table','Route table','',8),('mac_counters','MAC counters','',22),('mle_counters','MLE counters','',14),
 ('tx_total','MAC transmitted frames','frames',22),('rx_total','MAC received frames','frames',39),
 ('retransmission_rate','MAC retries / transmitted frames','%',33)]:
    group='radio' if key in ('tx_total','rx_total','retransmission_rate') else 'thread'
    metric(key,label,unit,group,attr,'Device Thread diagnostics. Role codes: 0 unspecified, 1 unassigned, 2 sleepy end device, 3 end device, 4 router-eligible end device, 5 router, 6 leader. Counter deltas are used for retry ratio; resets are treated as unknown. Tables contain only what this device reports.')
metric('ip_counters','IP counters','','thread',explanation='Requires an OTBR/network-diagnostic interface exposing IP counters.')
for key,label,unit in [('icd_detected','ICD detected',''),('idle_duration','Advertised idle mode duration','s'),
 ('active_duration','Advertised active mode duration','ms'),('active_threshold','Advertised active threshold','ms'),
 ('stay_supported','StayActiveRequest support',''),('requested_active','Requested active duration','ms'),
 ('promised_active','Promised active duration','ms'),('stay_success_rate','StayActiveRequest success rate','%')]:
    metric(key,label,unit,'icd',explanation='Matter ICD behavior is separate from Thread Sleepy End Device behavior. Polling does not force a sleeping device to wake. Promised duration is not measured radio-on time.')

DEFAULT_METRICS=['last_rssi','average_rssi','link_quality_in','requests','successful','failed','success_rate','timeout_rate','availability','read_duration','mean_latency','p95','actual_interval','role','neighbor_table','icd_detected']
DEFAULT = dict(schema_version=1,name='Connectivity experiment',description='',device_ids=[],interval=1.0,radio_interval=5.0,
 timeout=15.0,concurrency=1,allow_concurrent=False,limit_kind='time',duration_minutes=5.0,count=60,
 warmup_seconds=0.0,max_samples=100000,termination='automatic',rolling_window=60,record=True,auto_resume=False,
 mode='polling',duration_ms=60000,renew=False,failure_threshold=3,metrics=DEFAULT_METRICS,
 acquisition={'active':True,'radio':True,'cache':False,'otbr':False,'reports':False},
 visualizations={'cards':True,'charts':True,'rolling':True,'histogram':True,'cdf':True,'rssi_distribution':True,'success':True,'timeline':True,'topology':True},
 chart_window=300,retention_days=0,conditions={'distance_m':1,'environment':'Line of sight'},otbr_url='')
PRESETS = {
 'Distance and Range Test':['last_rssi','average_rssi','link_margin','link_quality_in','success_rate','timeout_rate','p95'],
 'Communication Reliability Test':[k for k,m in METRICS.items() if m['group']=='reliability'],
 'Latency and Jitter Test':[k for k,m in METRICS.items() if m['group']=='timing'],
 'Network Stability Test':[k for k,m in METRICS.items() if m['group']=='thread']+['reconnection_time'],
 'Sleep and ICD Test':[k for k,m in METRICS.items() if m['group']=='icd'],
 'Passive Monitoring':['last_rssi','average_rssi','role','channel','neighbor_table','partition_id'],
 'Full Characterization':list(METRICS),'Custom Experiment':DEFAULT_METRICS}
def validate(value):
    if not isinstance(value,dict): raise ValueError('Configuration must be an object')
    if value.get('schema_version',1)!=1: raise ValueError('Unsupported configuration schema version')
    unknown=set(value)-set(DEFAULT)
    if unknown: raise ValueError('Unknown settings: '+', '.join(sorted(unknown)))
    c=copy.deepcopy(DEFAULT); c.update(copy.deepcopy(value))
    for key,lo,hi in [('interval',0.1,3600),('radio_interval',0.1,3600),('timeout',0.1,120),
       ('duration_minutes',0.01,1440),('warmup_seconds',0,3600),('count',1,10000000),('max_samples',1,10000000),
       ('concurrency',1,16),('rolling_window',2,5000),('failure_threshold',1,1000),('duration_ms',1000,300000),
       ('chart_window',1,86400),('retention_days',0,36500)]:
        v=c[key]
        if isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or not lo<=v<=hi: raise ValueError(f'{key} must be {lo}-{hi}')
        if key in ('count','max_samples','concurrency','rolling_window','failure_threshold','duration_ms','retention_days') and int(v)!=v: raise ValueError(key+' must be an integer')
    for key in ('record','auto_resume','allow_concurrent','renew'):
        if type(c[key]) is not bool: raise ValueError(key+' must be boolean')
    for key in ('name','description','mode','limit_kind','termination','otbr_url'):
        if not isinstance(c[key],str) or len(c[key])>10000: raise ValueError('Invalid '+key)
    if c['mode'] not in ('idle','polling','extended') or c['limit_kind'] not in ('time','reads') or c['termination'] not in ('automatic','manual'): raise ValueError('Invalid experiment mode or limit')
    if c['otbr_url'] and not re.fullmatch(r'https?://[^/\s?#]+(?::\d+)?',c['otbr_url']): raise ValueError('OTBR URL must be an HTTP(S) origin without path or credentials')
    if '@' in c['otbr_url']: raise ValueError('Do not put credentials in the OTBR URL')
    if not isinstance(c['device_ids'],list) or len(c['device_ids'])>64 or any(not isinstance(n,str) or not n.isdecimal() for n in c['device_ids']): raise ValueError('Select up to 64 numeric Matter node IDs')
    c['device_ids']=list(dict.fromkeys(c['device_ids']))
    if not isinstance(c['metrics'],list) or any(k not in METRICS for k in c['metrics']): raise ValueError('Unknown metric')
    c['metrics']=list(dict.fromkeys(c['metrics']))
    for key in ('acquisition','visualizations'):
        if not isinstance(c[key],dict) or set(c[key])-set(DEFAULT[key]) or any(type(v) is not bool for v in c[key].values()): raise ValueError('Invalid '+key)
        c[key]={**DEFAULT[key],**c[key]}
    if not isinstance(c['conditions'],dict) or len(json.dumps(c['conditions'],allow_nan=False))>50000: raise ValueError('Invalid experimental conditions')
    return c

class ConfigManager:
    def __init__(self,path):
        self.path=Path(path);self.error=None;self.document=self.defaults()
        if self.path.exists():
            try:
                doc=json.loads(self.path.read_text(encoding='utf-8'))
                if doc.get('schema_version')!=1: raise ValueError('Unsupported profile schema')
                if not isinstance(doc.get('profiles'),dict) or not 1<=len(doc['profiles'])<=100: raise ValueError('Invalid profiles')
                doc['profiles']={self.profile_name(k):validate(v) for k,v in doc['profiles'].items()}
                if doc['selected'] not in doc['profiles']: raise ValueError('Selected profile missing')
                self.document=doc
            except Exception as e: self.error='Defaults recovered; original configuration preserved: '+str(e)
    @staticmethod
    def profile_name(name):
        if not isinstance(name,str) or not name.strip() or len(name)>100: raise ValueError('Profile name must be 1-100 characters')
        return name.strip()
    def defaults(self):
        profiles={}
        for name,metrics in PRESETS.items():
            c=copy.deepcopy(DEFAULT);c.update(name=name,metrics=metrics)
            if name=='Passive Monitoring':c.update(mode='idle',acquisition={'active':False,'radio':False,'cache':False,'otbr':False,'reports':True})
            profiles[name]=c
        return dict(schema_version=1,selected='Custom Experiment',profiles=profiles)
    @property
    def config(self):return copy.deepcopy(self.document['profiles'][self.document['selected']])
    def save(self,document):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(prefix='config-',suffix='.tmp',dir=self.path.parent)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:json.dump(document,f,indent=2,allow_nan=False);f.flush();os.fsync(f.fileno())
            os.replace(tmp,self.path)
            if hasattr(os,'O_DIRECTORY'):
                directory=os.open(self.path.parent,os.O_DIRECTORY)
                try:os.fsync(directory)
                finally:os.close(directory)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
        self.document=document;self.error=None
    def update(self,body):
        doc=copy.deepcopy(self.document);action=body.get('action','save');name=self.profile_name(body.get('name',doc['selected']))
        if action in ('save','import','duplicate'):
            if name not in doc['profiles'] and len(doc['profiles'])>=100:raise ValueError('Maximum 100 profiles')
            doc['profiles'][name]=validate(body.get('config',self.config));doc['selected']=name
        elif action=='select':
            if name not in doc['profiles']:raise ValueError('Profile not found')
            doc['selected']=name
        elif action=='delete':
            if name not in doc['profiles'] or len(doc['profiles'])<=1:raise ValueError('Keep at least one profile')
            del doc['profiles'][name]
            if doc['selected']==name:doc['selected']=next(iter(doc['profiles']))
        elif action=='rename':
            new=self.profile_name(body['new_name'])
            if name not in doc['profiles'] or new in doc['profiles']:raise ValueError('Profile missing or new name already exists')
            doc['profiles'][new]=doc['profiles'].pop(name)
            if doc['selected']==name:doc['selected']=new
        elif action=='defaults':doc['profiles'][name]=copy.deepcopy(DEFAULT);doc['selected']=name
        else:raise ValueError('Unknown profile action')
        self.save(doc)
        return copy.deepcopy(doc)
def paths_for(node,keys):
    a=node.get('attributes',{});paths=set()
    eps=sorted({p.split('/')[0] for p in a if '/53/' in p})
    for key in keys:
        m=METRICS[key];attr=m['attribute']
        if attr is not None:
            for ep in eps:
                candidates=range(22,56) if key=='mac_counters' else range(14,22) if key=='mle_counters' else (22,33) if key=='retransmission_rate' else (attr,)
                for n in candidates:
                    p=f'{ep}/53/{n}'
                    if p in a or n in (a.get(f'{ep}/53/65531') or []):paths.add(p)
        if m['group']=='icd':
            paths.update(p for p in a if '/70/' in p and int(p.split('/')[-1]) in (0,1,2,65529))
    return sorted(paths)
def capabilities(node):
    a=node.get('attributes',{});result={}
    for key,m in METRICS.items():
        status='supported';reason=m['explanation'];source='Application request analyzer';kind=m['kind']
        if m['attribute'] is not None:
            status='supported' if paths_for(node,[key]) else 'unsupported'
            source='Device Matter Thread Network Diagnostics (cluster 53)'
            if status=='unsupported':reason='Attribute absent from cache and advertised AttributeList. Device firmware must expose it.'
        elif key in ('icd_detected','requested_active','promised_active','stay_supported','stay_success_rate','idle_duration','active_duration','active_threshold'):
            source='Device Matter ICD Management (cluster 70)'
            attrs=[p for p in a if '/70/' in p]
            if not attrs and key!='icd_detected':status='unsupported';reason='ICD Management cluster not discovered.'
        elif key in ('link_margin','noise_floor','snr','raw_lqi','channel_occupancy','pdr','wake_frequency','wake_latency','duty_cycle','estimated_sleep','processing_duration','checkin_interval','reattach_duration','hop_count'):
            status='requires_external_instrumentation';source='Additional instrumentation'
        elif key in ('parent_id','parent_rssi','ip_counters'):
            status='unsupported';source='Additional Thread diagnostic interface'
        result[key]={**m,'status':status,'source':source,'reason':reason,'scope':'device'}
    return result
