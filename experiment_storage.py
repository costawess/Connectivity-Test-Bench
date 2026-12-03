"""Crash-safe storage, exact persisted latency quantiles, bounded rolling analyzers."""
import csv, io, json, math, sqlite3, statistics, zipfile
from collections import deque
from datetime import datetime, timezone, timedelta
from experiment_config import VERSION, METRICS
def utc():return datetime.now(timezone.utc).isoformat()
def dumps(value):return json.dumps(value,ensure_ascii=False,allow_nan=False)
class Storage:
    def __init__(self,db):
        self.db=db
        db.execute('PRAGMA journal_mode=WAL');db.execute('PRAGMA synchronous=FULL')
        db.executescript('''
          CREATE TABLE IF NOT EXISTS framework_runs(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS framework_samples(id INTEGER PRIMARY KEY,session TEXT,node TEXT,elapsed REAL,payload TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS framework_sample_lookup ON framework_samples(session,node,id);
          CREATE INDEX IF NOT EXISTS framework_latency_lookup ON framework_samples(session,node,elapsed);
          CREATE TABLE IF NOT EXISTS framework_events(id INTEGER PRIMARY KEY,session TEXT,payload TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS framework_checkpoint(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT);
        ''')
        db.commit()
    def recover(self):
        for sid,raw in self.db.execute('SELECT id,payload FROM framework_runs').fetchall():
            run=json.loads(raw)
            if run['state'] in ('Starting','Running','Paused'):
                run.update(state='Stopped',finished_at=utc(),end_reason='Application restarted; previous acquisition interrupted')
                self.save_run(run);self.event(sid,'restart','Previous run interrupted; no request is fabricated')
    def save_run(self,run):
        self.db.execute('INSERT OR REPLACE INTO framework_runs VALUES (?,?)',(run['id'],dumps(run)));self.db.commit()
    def add(self,sid,row):
        latency=row['elapsed_ms'] if row.get('ok') and row.get('source')=='remote_read' and not row.get('warmup') else None
        self.db.execute('INSERT INTO framework_samples(session,node,elapsed,payload) VALUES (?,?,?,?)',(sid,row['node_id'],latency,dumps(row)));self.db.commit()
    def event(self,sid,kind,text,data=None):
        row=dict(timestamp=utc(),kind=kind,text=text,data=data or {})
        self.db.execute('INSERT INTO framework_events(session,payload) VALUES (?,?)',(sid,dumps(row)));self.db.commit()
        return row
    def events(self,sid,limit=None):
        if limit:
            rows=[json.loads(r[0]) for r in self.db.execute('SELECT payload FROM framework_events WHERE session=? ORDER BY id DESC LIMIT ?',(sid,limit))]
            return list(reversed(rows))
        return [json.loads(r[0]) for r in self.db.execute('SELECT payload FROM framework_events WHERE session=? ORDER BY id',(sid,))]
    def run(self,sid):
        row=self.db.execute('SELECT payload FROM framework_runs WHERE id=?',(sid,)).fetchone()
        return json.loads(row[0]) if row else None
    def runs(self):
        return [json.loads(r[0]) for r in self.db.execute('SELECT payload FROM framework_runs ORDER BY rowid DESC')]
    def rows(self,sid,limit=None,maximum_id=None):
        if limit:
            sql='SELECT payload FROM (SELECT id,payload FROM framework_samples WHERE session=? ORDER BY id DESC LIMIT ?) ORDER BY id'
            args=(sid,limit)
        elif maximum_id is not None:sql='SELECT payload FROM framework_samples WHERE session=? AND id<=? ORDER BY id';args=(sid,maximum_id)
        else:sql='SELECT payload FROM framework_samples WHERE session=? ORDER BY id';args=(sid,)
        return (json.loads(r[0]) for r in self.db.execute(sql,args))
    def quantiles(self,sid,node):
        n=self.db.execute('SELECT COUNT(elapsed) FROM framework_samples WHERE session=? AND node=?',(sid,node)).fetchone()[0]
        if not n:return {}
        result={}
        for name,p in [('median_latency',.5),('p90',.9),('p95',.95),('p99',.99)]:
            pos=(n-1)*p;lo=math.floor(pos)
            vals=[r[0] for r in self.db.execute('SELECT elapsed FROM framework_samples WHERE session=? AND node=? AND elapsed IS NOT NULL ORDER BY elapsed LIMIT 2 OFFSET ?',(sid,node,lo))]
            result[name]=vals[0]+(vals[-1]-vals[0])*(pos-lo)
        return result
    def delete(self,sid):
        for table in ('framework_samples','framework_events'):self.db.execute('DELETE FROM '+table+' WHERE session=?',(sid,))
        self.db.execute('DELETE FROM framework_runs WHERE id=?',(sid,));self.db.commit()
    def retention(self,days,active=None):
        if not days:return
        cutoff=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat()
        for run in self.runs():
            if run['id']!=active and run['started_at']<cutoff:self.delete(run['id'])
    def checkpoint(self,value):
        self.db.execute('INSERT OR REPLACE INTO framework_checkpoint VALUES (1,?)',(dumps(value),));self.db.commit()
    def last_checkpoint(self):
        row=self.db.execute('SELECT payload FROM framework_checkpoint WHERE id=1').fetchone()
        return json.loads(row[0]) if row else {}
    def usage(self):
        return dict(database_bytes=self.db.execute('PRAGMA page_count').fetchone()[0]*self.db.execute('PRAGMA page_size').fetchone()[0],
                    recorded_samples=self.db.execute('SELECT COUNT(*) FROM framework_samples').fetchone()[0],
                    reusable_bytes=self.db.execute('PRAGMA freelist_count').fetchone()[0]*self.db.execute('PRAGMA page_size').fetchone()[0])
class Moments:
    def __init__(self):self.n=0;self.mean=0;self.m2=0;self.minimum=None;self.maximum=None
    def add(self,v):
        self.n+=1;d=v-self.mean;self.mean+=d/self.n;self.m2+=d*(v-self.mean)
        self.minimum=v if self.minimum is None else min(self.minimum,v);self.maximum=v if self.maximum is None else max(self.maximum,v)
    @property
    def std(self):return math.sqrt(max(0,self.m2/self.n)) if self.n else None
class Analyzer:
    def __init__(self,window=60,threshold=3):
        self.window=deque(maxlen=window);self.threshold=threshold;self.total=0;self.success=0;self.timeouts=0
        self.consecutive=0;self.max_consecutive=0;self.available=0;self.disconnections=0
        self.first_failure=None;self.outage_start=None;self.outage_total=0;self.outage_max=0;self.recovery=None
        self.latency=Moments();self.intervals=Moments();self.delays=Moments();self.jitter=Moments();self.last_latency=None
        self.last_time=None;self.last={};self.links={};self.latest_values={};self.stay_attempts=0;self.stay_success=0
    def add(self,row):
        if row.get('warmup'):return
        self.window.append(row);self.last=row;now=row['offset_s'];self.last_time=now
        for key,value in row.get('values',{}).items():
            if value is not None:self.latest_values[key]=value
        if row.get('source')=='remote_read':
            self.total+=1
            if row['ok']:
                self.success+=1;self.consecutive=0
                if self.outage_start is not None:
                    self.recovery=max(0,now-self.outage_start);self.outage_total+=self.recovery
                    self.outage_max=max(self.outage_max,self.recovery);self.outage_start=None
                self.first_failure=None
                v=row['elapsed_ms'];self.latency.add(v)
                if self.last_latency is not None:self.jitter.add(abs(v-self.last_latency))
                self.last_latency=v
            else:
                self.timeouts+=bool(row.get('timeout'));self.consecutive+=1;self.max_consecutive=max(self.max_consecutive,self.consecutive)
                if self.first_failure is None:self.first_failure=now
                if self.consecutive>=self.threshold and self.outage_start is None:self.outage_start=self.first_failure;self.disconnections+=1
            self.available+=self.consecutive<self.threshold
        if row.get('actual_interval_s') is not None:self.intervals.add(row['actual_interval_s'])
        if row.get('scheduling_delay_ms') is not None:self.delays.add(row['scheduling_delay_ms'])
        for link in row.get('neighbors',[]):
            name=link['neighbor'];stats=self.links.setdefault(name,Moments())
            if isinstance(link.get('last_rssi'),(float,int)):stats.add(link['last_rssi'])
    def summary(self,now=None,quantiles=None):
        live=max(0,(now if now is not None else self.last_time or 0)-self.outage_start) if self.outage_start is not None else 0
        out=dict(requests=self.total,successful=self.success,failed=self.total-self.success,
          success_rate=100*self.success/self.total if self.total else None,
          failure_rate=100*(self.total-self.success)/self.total if self.total else None,
          timeout_rate=100*self.timeouts/self.total if self.total else None,
          consecutive_failures=self.consecutive,max_consecutive_failures=self.max_consecutive,
          availability=100*self.available/self.total if self.total else None,
          disconnections=self.disconnections,maximum_outage=max(self.outage_max,live),total_outage=self.outage_total+live,
          recovery_time=self.recovery,reconnection_time=self.recovery,read_duration=self.last.get('elapsed_ms') if self.last.get('ok') and self.last.get('source')=='remote_read' else None,
          mean_latency=self.latency.mean if self.latency.n else None,min_latency=self.latency.minimum,max_latency=self.latency.maximum,
          latency_std=self.latency.std,jitter=self.jitter.mean if self.jitter.n else None,
          actual_interval=self.intervals.mean if self.intervals.n else None,scheduling_delay=self.delays.mean if self.delays.n else None,
          stay_success_rate=100*self.stay_success/self.stay_attempts if self.stay_attempts else None)
        out.update(self.latest_values);out.update(quantiles or {})
        out['links']={key:dict(minimum_rssi=s.minimum,maximum_rssi=s.maximum,rssi_std=s.std,observations=s.n) for key,s in self.links.items()}
        for key in ('minimum_rssi','maximum_rssi','rssi_std'):
            out[key]=[dict(neighbor=link,value=values[key]) for link,values in out['links'].items()]
        return out
    def rolling(self):
        a=Analyzer(len(self.window) or 2,self.threshold)
        for row in self.window:a.add(row)
        values=sorted(r['elapsed_ms'] for r in self.window if r.get('ok') and r.get('source')=='remote_read')
        q={}
        if values:
            for name,p in [('median_latency',.5),('p90',.9),('p95',.95),('p99',.99)]:
                pos=(len(values)-1)*p;lo=math.floor(pos);hi=math.ceil(pos);q[name]=values[lo]+(values[hi]-values[lo])*(pos-lo)
        return a.summary(quantiles=q)
def csv_text(rows):
    out=io.StringIO();writer=csv.DictWriter(out,fieldnames=['timestamp','source_timestamp','node_id','sequence','offset_s','source','freshness','warmup','ok','timeout','elapsed_ms','actual_interval_s','scheduling_delay_ms','error','requested_paths','neighbors','values','measurements','raw','conditions'])
    writer.writeheader()
    for row in rows:
        writer.writerow({k:dumps(v) if isinstance(v,(dict,list)) else v for k,v in row.items() if k in writer.fieldnames})
    return out.getvalue()
class ExportManager:
    def __init__(self,storage):self.storage=storage
    def package(self,sid,summaries,include_rows=True):
        run=self.storage.run(sid)
        if not run:raise ValueError('Experiment not found')
        return dict(schema_version=1,application_version=VERSION,experiment=run,raw_measurements=list(self.storage.rows(sid)) if include_rows else None,
          aggregated_statistics=summaries,events=self.storage.events(sid),configuration=run.get('initial_configuration',run['configuration']),
          devices=run['devices'],capabilities=run['capabilities'],metric_definitions=METRICS)
    def zip(self,package):
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
            for key in ('experiment','aggregated_statistics','events','configuration','devices','capabilities','metric_definitions'):
                z.writestr(key+'.json',dumps(package[key]))
            z.writestr('measurements.json',dumps(package['raw_measurements']))
            z.writestr('measurements.csv',csv_text(package['raw_measurements']))
            z.writestr('manifest.json',dumps({k:package[k] for k in ('schema_version','application_version')}))
        return out.getvalue()
