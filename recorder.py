#!/usr/bin/env python3
"""Preview-only recorder; stdlib, no robot SDK, no upstream writes."""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import signal
import socket
import sys
import tarfile
import threading
import time
import uuid
import urllib.request
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from auth import Auth
from quality import assess_session
from tasks import TaskStore
from state_export import export_states

SCHEMA = 'go2-preview-v1'
LIMITATIONS = ['JPEG is decoded/re-encoded preview, not raw camera data',
               'XYZ is sampled decoded voxel-map geometry in odom, not raw lidar returns',
               'No high-rate raw IMU stream; low-frequency robot-reported IMU and joints are preserved where available',
               'No source capture timestamp for JPEG/XYZ; receive timestamps do not prove synchronization',
               'Status pose timestamp is preserved in JSON but is not paired to JPEG/XYZ',
               'P95 synchronization error has NOT been measured; wall clock is untrusted']

def task_metadata(value):
    if value is None:value={}
    fields={'task_id':160,'operator':160,'site':160,'scenario':160,'notes':1024}
    if not isinstance(value,dict) or set(value)-set(fields):
        raise ValueError('Task metadata accepts task_id, operator, site, scenario, notes only')
    for key,content in value.items():
        if not isinstance(content,str) or len(content)>fields[key]:
            raise ValueError('Invalid task metadata field: '+key)
    return {key:value.get(key,'').strip() for key in fields}

def provenance():
    base=Path(__file__).parent
    names=['recorder.py','auth.py','quality.py','tasks.py','extract.py','state_export.py','index.html','ui.js']
    return {'python':sys.version.split()[0],
        'file_sha256_at_start':{name:hashlib.sha256((base/name).read_bytes()).hexdigest()
            for name in names if (base/name).is_file()},
        'hash_scope':'Files on disk at session start, not a measurement of loaded process memory'}

class Recorder:
    def __init__(self, root, source='http://127.0.0.1:18888', segment_seconds=60,
                 segment_bytes=64*1024*1024, minimum_free=1024*1024*1024, points_poll_hz=10,
                 max_seconds=0, communication=False, storage=None):
        self.root = Path(root); self.root.mkdir(parents=True, exist_ok=True)
        self.storage_root = Path(storage) if storage else self.root
        if storage and not self.storage_root.is_dir():
            raise ValueError('External capture storage is not mounted')
        if source != 'http://127.0.0.1:18888':
            raise ValueError('Only the existing local viewer is permitted')
        self.source = source
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.segment_seconds = segment_seconds; self.segment_bytes = segment_bytes
        self.minimum_free = minimum_free
        self.max_seconds=float(max_seconds)
        if not 0<=self.max_seconds<=3600:raise ValueError('Session limit must be 0..3600 seconds; zero means manual stop')
        self.communication=communication
        self.points_poll_hz=float(points_poll_hz)
        if not 1<=self.points_poll_hz<=10:raise ValueError('Point polling must be between 1 and 10 Hz')
        self.lock = threading.RLock(); self.lifecycle = threading.Lock()
        self.thread = None; self.session = None; self.halt = threading.Event()
        self.tasks=TaskStore(self.root/'_tasks');self.preview_jpeg=None;self.recovery=[]
        self.active_marker=self.root/'.active-session'
        self.source_readiness={'state':'checking','message':'正在检查视频及点云更新','checked_monotonic_ns':None}
        self.monitor_stop=threading.Event();self.monitor_thread=None

    @staticmethod
    def source_progress(first,latest):
        if not latest.get('connected'):return 'source_disconnected','原查看器尚未连接机器人，不能开始采集'
        if not latest.get('video',{}).get('ready') or latest.get('video',{}).get('frames',0)<=first.get('video',{}).get('frames',0):
            return 'video_not_advancing','视频尚未持续更新，不能开始采集'
        if latest.get('lidar',{}).get('point_version',0)<=first.get('lidar',{}).get('point_version',0):
            return 'points_not_advancing','点云尚未持续更新，缓存点云不能作为新数据采集'
        return 'ready','视频与点云正在更新，可以开始采集'

    def monitor_source(self):
        previous=None
        while not self.monitor_stop.is_set():
            try:
                code,headers,body,start,end=self.fetch('/api/status');latest=json.loads(body)
                if code!=200:raise ValueError('Source HTTP status '+str(code))
                state,message=self.source_progress(previous,latest) if previous else ('checking','采集服务已启动，正在确认数据持续更新')
                previous=latest
            except Exception:
                state,message='source_unavailable','原查看器不可用，等待数据源恢复';previous=None
            with self.lock:self.source_readiness={'state':state,'message':message,'checked_monotonic_ns':time.monotonic_ns()}
            self.monitor_stop.wait(2)

    def start_monitor(self):
        self.monitor_thread=threading.Thread(target=self.monitor_source,daemon=True);self.monitor_thread.start()

    def communication_progress(self,capture,now=None):
        now=time.monotonic() if now is None else now
        topics=(capture.get('mirror') or {}).get('topics',{})
        for topic,label in (('rt/utlidar/voxel_map_compressed','完整点云'),('video_jpeg_with_media_time','视频')):
            prior=self.comm_progress.setdefault(topic,{'count':0,'last_advanced':self.comm_started})
            count=topics.get(topic,0)
            if count>prior['count']:prior.update(count=count,last_advanced=now)
            elif now-prior['last_advanced']>=10:
                self.session['stop_reason']='required_stream_stalled'
                raise ValueError(label+'连续10秒未更新，停止采集并保留已有数据')

    def recover_interrupted(self):
        """Run only after binding the sole recorder port; never resume a session."""
        targets=[]
        try:
            sid=self.active_marker.read_text(encoding='ascii').strip()
            if re.fullmatch(r'[0-9]{8}T[0-9]{6}-[a-f0-9]{8}',sid):targets=[self.root/sid]
        except OSError:pass
        if not targets:
            # Legacy internal sessions are cheap to inspect. Historical external
            # symlinks can contain many GiB and are never walked during startup.
            targets=[path for path in sorted(self.root.iterdir()) if not path.is_symlink()]
        for path in targets:
            try:
                manifest=path/'manifest.json'
                if not path.is_dir() or not manifest.is_file():continue
                value=json.loads(manifest.read_text(encoding='utf-8'))
            except (OSError,UnicodeError,json.JSONDecodeError,ValueError) as exc:
                self.recovery.append({'id':path.name,'state':'unavailable',
                    'message':'Saved session storage unavailable; skipped safely: '+type(exc).__name__})
                continue
            if value.get('state')!='recording':continue
            sid=value['id'];capture=None
            if self.communication:
                try:status=self.comm('status')
                except OSError:status={'active':False}
                if status.get('active'):
                    if status.get('session_id')!=sid:raise RuntimeError('Unmatched communication capture; maintenance required')
                    capture=self.comm('stop',session_id=sid,reason='recorder_restart_recovery')
            value.update(state='interrupted',last_error='Collector restarted; previous session was interrupted and was not resumed',
                         recovery_wall_ns=time.time_ns(),recovery_policy='Preserve existing bytes; never automatically resume recording')
            if capture:value['communication_capture']=capture
            tmp=manifest.with_suffix('.recovery-tmp');tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(str(tmp),str(manifest))
            (path/'quality.json').write_text(json.dumps({
                'session_ended_cleanly':False,'integrity_ok':None,
                'integrity_verification':'deferred; interrupted payload was preserved without startup scanning',
                'session_id':sid},indent=2),encoding='utf-8')
            self.recovery.append({'id':sid,'state':'interrupted','message':value['last_error']})
            try:self.active_marker.unlink()
            except FileNotFoundError:pass

    def comm(self,op,**values):
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
            client.settimeout(7);client.connect(str(Path(__file__).parent/'passive-capture.sock'))
            client.sendall((json.dumps(dict(values,op=op))+'\n').encode())
            with client.makefile('rb') as response:answer=json.loads(response.readline(65537))
        if not answer['ok']:raise ValueError(answer.get('error','Communication capture failed'))
        return answer['result']

    def snapshot(self):
        with self.lock:
            active=self.session and self.session['state']=='recording'
            health={}
            for kind in ('video','points','status'):
                stamp=(self.session or {}).get('last_receipt_monotonic_ns',{}).get(kind)
                age=(time.monotonic_ns()-stamp)/1e9 if stamp is not None else None
                health[kind]={'age_seconds':age,'state':('idle' if not active else
                    'waiting' if age is None else 'stale' if age>3 else 'receiving')}
            summaries=[]
            for path in sorted(self.root.iterdir()):
                try:
                    if path.is_dir() and (path/'manifest.json').exists():
                        manifest=json.loads((path/'manifest.json').read_text())
                        summary={k:manifest.get(k) for k in ('id','label','task','state','video','points','status','bytes','errors','last_error','recording_mode','communication_records','complete_cloud_messages','bytes_total')}
                        started=manifest.get('started_monotonic_ns');stopped=manifest.get('stopped_monotonic_ns')
                        estimated=False
                        if not isinstance(stopped,int):
                            receipts=manifest.get('last_receipt_monotonic_ns') or {}
                            values=[v for v in receipts.values() if isinstance(v,int)] if isinstance(receipts,dict) else []
                            if values:stopped=max(values);estimated=True
                        if isinstance(started,int) and isinstance(stopped,int) and stopped>=started:
                            summary['duration_seconds']=round((stopped-started)/1e9,3)
                            summary['duration_estimated']=estimated
                        summaries.append(summary)
                except (ValueError,OSError):pass
            tasks=self.tasks.list()
            if self.session:
                capture=self.session.get('communication_live',{})
                if self.session['state']=='stopped':capture=self.session.get('communication_capture',{})
                mirror=capture.get('mirror') or (capture.get('last_capture') or {}).get('mirror') or {}
                self.session['communication_records']=mirror.get('counts',{}).get('written',0)
                self.session['complete_cloud_messages']=mirror.get('topics',{}).get('rt/utlidar/voxel_map_compressed',0)
                self.session['bytes_total']=self.session['bytes']+mirror.get('counts',{}).get('written_bytes',0)
            by_id={s['id']:s for s in summaries}
            for task in tasks:
                last=by_id.get(task['session_ids'][-1]) if task['session_ids'] else None
                task['state']='recording' if active and self.session['task']['task_id']==task['id'] else 'saved' if last and last['state']=='stopped' else 'interrupted' if last else 'ready'
            return {'schema': SCHEMA, 'limitations': LIMITATIONS, 'source': self.source,
                    'disk_free_bytes': shutil.disk_usage(self.storage_root).free,
                    'storage_path':str(self.storage_root),
                    'storage_external':self.storage_root != self.root,
                    'session': json.loads(json.dumps(self.session)) if self.session else None,
                    'stream_health':health,
                    'startup_recovery':self.recovery,
                    'source_readiness':dict(self.source_readiness),
                    'timing_notice':'接收时间和视频媒体时间不是曝光时间；墙钟未校准，P95≤10 ms同步未验证',
                    'tasks':tasks,
                    'sessions': [s['id'] for s in summaries], 'session_summaries':summaries}

    def save_manifest(self):
        target = self.path / 'manifest.json'
        tmp = target.with_suffix('.tmp')
        tmp.write_text(json.dumps(dict(self.session, limitations=LIMITATIONS, schema=SCHEMA,
            source=self.source, segment_seconds=self.segment_seconds,
            segment_bytes=self.segment_bytes), ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(str(tmp), str(target))

    def start(self, label='', task=None, source_check=None):
        task=task_metadata(task)
        with self.lifecycle, self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError('A session is already running')
            if shutil.disk_usage(self.storage_root).free < self.minimum_free:
                raise ValueError('Insufficient free space')
            sid = time.strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8]
            catalog_path=self.root/sid
            self.path=self.storage_root/sid
            self.path.mkdir()
            if self.storage_root != self.root:
                try:catalog_path.symlink_to(self.path,target_is_directory=True)
                except Exception:
                    self.path.rmdir()
                    raise
            self.session = {'id': sid, 'label': str(label)[:120], 'state': 'recording',
                'max_session_seconds':self.max_seconds,'source_check':source_check,
                'task':task, 'software_provenance':provenance(),
                'recording_mode':'preview_only',
                'capture_policy':{'point_snapshot_poll_hz_max':self.points_poll_hz,'status_poll_hz_max':1,
                    'point_delivery':'latest snapshot, best effort; no history queue',
                    'video_profile':(source_check or {}).get('video_profile'),
                    'profile_name':'jpeg_space_saver_v1' if (source_check or {}).get('video_profile') else 'upstream_default'},
                'source_capabilities':{'jpeg_preview':True,'sampled_voxel_xyz':True,
                    'status_json':True,'raw_lidar':False,'raw_imu':False,
                    'video_media_time':False,'video_exposure_time':False},
                'synchronization_requirement':{'p95_max_ms':10,'measured_p95_ms':None,
                    'assessment':'NOT_VERIFIED','clock_domain':'recorder host receive clock only'},
                'host': socket.gethostname(), 'wall_clock_trusted': False,
                'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip() if Path('/proc/sys/kernel/random/boot_id').exists() else None,
                'started_wall_ns': time.time_ns(), 'started_monotonic_ns': time.monotonic_ns(),
                'video': 0, 'points': 0, 'status': 0, 'bytes': 0, 'errors': 0,
                'last_receipt_monotonic_ns':{}, 'upstream_connected':None,
                'last_error': None, 'segments': 0, 'source_sequence_gaps': 0}
            self.halt = threading.Event(); self.previous = {}; self.seq = 0
            self.preview_jpeg=None
            self.initial_point_version=source_check['point_version'] if source_check else -1
            self.data = self.index = None; self.segment_size = 0
            self.save_manifest()
            marker_tmp=self.active_marker.with_suffix('.tmp')
            marker_tmp.write_text(sid+'\n',encoding='ascii')
            os.replace(str(marker_tmp),str(self.active_marker))
            if self.communication:
                try:
                    self.comm('start',session_id=sid,duration_seconds=self.max_seconds)
                    self.comm_started=time.monotonic();self.comm_progress={}
                    self.session['recording_mode']='communication_plus_preview'
                    self.session['required_stream_policy']={'topics':['rt/utlidar/voxel_map_compressed','video_jpeg_with_media_time'],'stop_after_no_progress_seconds':10,'clock':'host monotonic; not a synchronization check'}
                    self.session['communication_source']='complete retained post-DTLS messages before local sampling; not laser returns'
                    self.save_manifest()
                except Exception as exc:
                    try:self.active_marker.unlink()
                    except FileNotFoundError:pass
                    self.session.update(state='stopped',last_error=str(exc),errors=1);self.save_manifest()
                    raise ValueError('Complete communication recorder unavailable: '+str(exc))
            self.thread = threading.Thread(target=self.run, daemon=True); self.thread.start()
            return dict(self.session)

    def preflight_source(self):
        try:
            code,headers,body,start,end=self.fetch('/api/status');first=json.loads(body)
            time.sleep(.5)
            code,headers,body,start,end=self.fetch('/api/status');source=json.loads(body)
        except (OSError,ValueError):
            raise ValueError('无法读取数据源，请检查原查看器是否在线')
        state,message=self.source_progress(first,source)
        if code!=200 or state!='ready':raise ValueError(message)
        source_check={'video_fresh':True,'point_version':int(source.get('lidar',{}).get('point_version',0)),
            'point_fresh_at_start':source.get('lidar',{}).get('point_version',0)>first.get('lidar',{}).get('point_version',0),
            'policy':'Save only point versions newer than the preflight baseline; cached geometry is not a new sample',
            'battery_percent':None,'battery_monitoring':'operator required; no reliable telemetry',
            'video_profile':(source.get('video') or {}).get('profile')}
        return source_check

    def start_task(self,task_id):
        task=self.tasks.get(task_id);source_check=self.preflight_source()
        session=self.start(task['name'],{'task_id':task['id'],'operator':task['operator'],
            'site':task['site'],'notes':task['notes']},source_check=source_check)
        try:self.tasks.add_session(task_id,session['id'])
        except OSError:
            self.stop();raise ValueError('Could not save task state; recording stopped')
        return session

    def stop(self):
        with self.lifecycle:
            self.halt.set()
            if self.thread: self.thread.join(timeout=9)
            if self.thread and self.thread.is_alive():
                raise ValueError('Stopping; wait for the current bounded read to finish')
            return self.snapshot()

    def record(self, kind, body, meta):
        try: self._record(kind, body, meta)
        except Exception as exc:
            self.error(exc); self.halt.set()

    def _record(self, kind, body, meta):
        with self.lock:
            if self.halt.is_set(): return
            if shutil.disk_usage(self.storage_root).free < self.minimum_free:
                self.session['last_error'] = 'Low disk space; recording stopped'
                self.halt.set(); return
            now = time.monotonic()
            if self.data is None or now-self.segment_started >= self.segment_seconds or self.segment_size+len(body) > self.segment_bytes:
                self.close_segment()
                number = self.session['segments']; self.session['segments'] += 1
                self.segment_name = 'segment-%05d' % number
                self.data = (self.path/(self.segment_name+'.bin')).open('xb')
                self.index = (self.path/(self.segment_name+'.jsonl')).open('x', encoding='utf-8')
                self.segment_started = now; self.segment_size = 0
                self.save_manifest()
            source_seq = meta.get('source_sequence')
            previous = self.previous.get(kind)
            gap = 0
            if source_seq is not None and kind in self.previous:
                gap = max(0, source_seq-self.previous[kind]-1)
            if source_seq is not None: self.previous[kind] = source_seq
            item = dict(meta, record_id=self.seq, kind=kind, offset=self.segment_size,
                payload_sha256=hashlib.sha256(body).hexdigest(),
                length=len(body), received_wall_ns=time.time_ns(),
                received_monotonic_ns=time.monotonic_ns(), source_capture_timestamp=None,
                source_sequence_gap=gap,
                source_sequence_reset=(source_seq is not None and previous is not None and
                                       source_seq < previous))
            self.data.write(body); self.data.flush()
            self.index.write(json.dumps(item, ensure_ascii=False)+'\n'); self.index.flush()
            self.segment_size += len(body); self.seq += 1
            self.session[kind] += 1; self.session['bytes'] += len(body)
            if kind=='video':self.preview_jpeg=body
            self.session['last_receipt_monotonic_ns'][kind]=item['received_monotonic_ns']
            self.session['source_sequence_gaps'] += gap

    def close_segment(self):
        for f in (self.data, self.index):
            if f:
                f.flush(); os.fsync(f.fileno()); f.close()
        self.data = self.index = None

    def error(self, exc):
        with self.lock:
            self.session['errors'] += 1
            self.session['last_error'] = '%s: %s' % (type(exc).__name__, exc)

    def fetch(self, path):
        start = time.monotonic_ns()
        with self.opener.open(self.source+path, timeout=2) as response:
            body = response.read(8*1024*1024+1)
            if len(body)>8*1024*1024: raise ValueError('Oversize response')
            return response.status, response.headers, body, start, time.monotonic_ns()

    def poll(self, kind):
        version = self.initial_point_version if kind=='points' else -1
        while not self.halt.is_set():
            cycle_started=time.monotonic()
            try:
                path = '/api/status' if kind == 'status' else '/api/points.bin?since=%d' % version
                status, headers, body, start, end = self.fetch(path)
                if status == 200:
                    meta = {'endpoint': path.split('?')[0], 'request_start_monotonic_ns': start,
                            'body_end_monotonic_ns': end}
                    if kind == 'points':
                        next_version=int(headers['X-Version'])
                        if next_version==version:
                            self.halt.wait(1/self.points_poll_hz);continue
                        version = next_version; count = int(headers['X-Point-Count'])
                        if len(body) != count*12: raise ValueError('Invalid XYZ size')
                        meta.update(source_sequence=version, point_count=count,
                            encoding='little-endian float32 XYZ', frame_id='odom', raw=False)
                    else:
                        source_status=json.loads(body); meta.update(encoding='UTF-8 JSON', raw=False)
                        with self.lock:self.session['upstream_connected']=source_status.get('connected')
                        if self.communication:
                            capture=self.comm('status');self.session['communication_live']=capture
                            mirror=capture.get('mirror') or {}
                            if not capture['active'] or mirror.get('sink_failed') or mirror.get('counts',{}).get('queue_full',0):
                                raise ValueError('Communication capture stopped or lost queued records')
                            self.communication_progress(capture)
                            if source_status.get('connected') is False:raise ValueError('Robot data source disconnected')
                    self.record(kind, body, meta)
            except Exception as exc:
                self.error(exc)
                if self.communication and kind=='status':self.halt.set()
            # Bound local HTTP polling; this never opens another robot connection.
            self.halt.wait(max(.01,(1 if kind=='status' else 1/self.points_poll_hz)-(time.monotonic()-cycle_started)))

    def video(self):
        while not self.halt.is_set():
            try:
                with self.opener.open(self.source+'/video.mjpg', timeout=2) as response:
                    while not self.halt.is_set():
                        line = response.readline(8192)
                        if not line: raise EOFError('MJPEG stream closed')
                        if line.strip() != b'--frame': continue
                        headers = {}
                        for _ in range(20):
                            line = response.readline(8192)
                            if line in (b'\r\n', b'\n'): break
                            key, value = line.decode('ascii').split(':',1)
                            headers[key.lower()] = value.strip()
                        else: raise ValueError('Too many MJPEG headers')
                        header_time = time.monotonic_ns()
                        size = int(headers['content-length'])
                        if not 0<size<=2*1024*1024: raise ValueError('Invalid JPEG size')
                        body = response.read(size)
                        if len(body)!=size or not body.startswith(b'\xff\xd8') or not body.endswith(b'\xff\xd9'):
                            raise ValueError('Incomplete JPEG')
                        self.record('video', body, {'endpoint':'/video.mjpg', 'encoding':'JPEG preview',
                            'source_sequence':int(headers['x-sequence']), 'raw':False,
                            'part_headers_received_monotonic_ns':header_time,
                            'body_end_monotonic_ns':time.monotonic_ns()})
            except Exception as exc:
                self.error(exc); self.halt.wait(1)

    def guarded(self, function):
        try: function()
        except Exception as exc:
            self.error(exc); self.halt.set()

    def run(self):
        def expired():
            with self.lock:self.session['stop_reason']='session_duration_limit'
            self.halt.set()
        timer=threading.Timer(self.max_seconds,expired) if self.max_seconds else None
        if timer:timer.daemon=True;timer.start()
        workers = [threading.Thread(target=self.guarded, args=(fn,), daemon=True)
                   for fn in (self.video, lambda:self.poll('points'), lambda:self.poll('status'))]
        try:
            for worker in workers: worker.start()
            for worker in workers: worker.join()
        finally:
            if timer:timer.cancel()
            if self.communication:
                try:self.session['communication_capture']=self.comm('stop',session_id=self.session['id'],reason='recorder_stop')
                except Exception as exc:self.error(exc)
            with self.lock:
                self.close_segment()
                self.session.update(state='stopped', stopped_wall_ns=time.time_ns(),
                                    stopped_monotonic_ns=time.monotonic_ns())
                if self.communication:
                    try:
                        state_report,_=export_states(self.path)
                        self.session['telemetry_export']={'file':'telemetry.jsonl','fields_file':'telemetry-fields.json','counts':state_report['counts']}
                    except Exception as exc:self.error(exc)
                self.snapshot()
                self.save_manifest()
                try:
                    (self.path/'quality.json').write_text(json.dumps(assess_session(self.path),indent=2),encoding='utf-8')
                except Exception as exc:self.error(exc);self.save_manifest()
                try:self.active_marker.unlink()
                except FileNotFoundError:pass

def handler(recorder,auth):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def reply(self, status, value, cookie=None):
            body = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8')
            self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(body)))
            if cookie:self.send_header('Set-Cookie',cookie)
            self.end_headers(); self.wfile.write(body)
        def do_GET(self):
            if self.path in ('/','/ui.js'):
                body = Path(__file__).with_name('index.html' if self.path=='/' else 'ui.js').read_bytes()
                self.send_response(200); self.send_header('Content-Type',('text/html' if self.path=='/' else 'text/javascript')+'; charset=utf-8')
                self.send_header('Cache-Control','no-store')
                self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
            elif not auth.authorized(self.headers.get('Cookie')):self.reply(401,{'error':'Login required'})
            elif self.path=='/api/status': self.reply(200,recorder.snapshot())
            elif self.path.split('?',1)[0]=='/api/preview.jpg':
                with recorder.lock:body=recorder.preview_jpeg
                if body is None:self.reply(404,{'error':'No recorded image yet'});return
                self.send_response(200);self.send_header('Content-Type','image/jpeg')
                self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(body)))
                self.end_headers();self.wfile.write(body)
            elif re.fullmatch(r'/api/quality/[0-9]{8}T[0-9]{6}-[a-f0-9]{8}',self.path):
                path=recorder.root/self.path.rsplit('/',1)[1]/'quality.json'
                if path.is_file():self.reply(200,json.loads(path.read_text()))
                else:self.reply(404,{'error':'No finalized quality report'})
            elif re.fullmatch(r'/export/[0-9]{8}T[0-9]{6}-[a-f0-9]{8}',self.path):
                sid=self.path.rsplit('/',1)[1]; path=recorder.root/sid
                with recorder.lifecycle:
                    active=recorder.thread and recorder.thread.is_alive() and recorder.session['id']==sid
                    if active: self.reply(409,{'error':'Stop this session before export'}); return
                    if not (path/'manifest.json').is_file(): self.reply(404,{'error':'Unknown session'}); return
                    self.send_response(200); self.send_header('Content-Type','application/x-tar')
                    self.send_header('Content-Disposition','attachment; filename="'+sid+'.tar"'); self.end_headers()
                    try:
                        with tarfile.open(fileobj=self.wfile,mode='w|') as archive:
                            archive.add(str(path),arcname=sid,recursive=True)
                            instructions=('GO2 collection: see manifest recording_mode and OPERATOR_GUIDE.md.\n'
                                'Top-level segments are JPEG/XYZ preview. If present, communication/ retains complete received messages before local sampling, robot poses and JPEG media times.\n'
                                'Communication point clouds are NOT raw laser returns. Low-frequency reported IMU/joints are saved where available; high-rate raw IMU is not verified.\n'
                                'Extract this archive, open a terminal in this folder, then run:\n'
                                '  python extract.py . extracted\n'
                                'JPEG images and PLY preview point clouds will appear in extracted/.\n'
                                'Original segments, timestamps and quality report are preserved.\n'
                                'For a shareable ZIP, offline frame player and MJPEG AVI video, run:\n'
                                '  python prepare_delivery.py . ../delivery-'+sid+'\n'
                                'Optional: add --pseudocolor using a Python with Pillow.\n'
                                'Pseudocolor is SIMULATED, NOT thermal imaging or temperature measurement.\n'
                                'Source capture timestamps/synchronization have not been validated.\n').encode()
                            additions=[('README.txt',instructions)]
                            additions.extend((name,Path(__file__).with_name(name).read_bytes()) for name in ('extract.py','prepare_delivery.py','video_export.py','OPERATOR_GUIDE.md'))
                            for name,data in additions:
                                info=tarfile.TarInfo(sid+'/'+name);info.size=len(data);archive.addfile(info,io.BytesIO(data))
                    except (BrokenPipeError,ConnectionResetError): pass
            else: self.reply(404,{'error':'Not found'})
        def do_POST(self):
            # JSON-only same-origin requests; this API has no robot control or proxy route.
            origin=self.headers.get('Origin')
            if origin and origin != 'http://'+self.headers.get('Host',''):
                self.reply(403,{'error':'Cross-origin request rejected'}); return
            if self.headers.get('Content-Type','').split(';')[0]!='application/json':
                self.reply(415,{'error':'JSON required'}); return
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<=length<=8192: raise ValueError('Invalid body size')
                data=json.loads(self.rfile.read(length) or b'{}')
                if self.path=='/api/login':
                    key=auth.login(data.get('token'),self.client_address[0])
                    if not key:self.reply(401,{'error':'Invalid token or login rate limit'});return
                    self.reply(200,{'ok':True},'go2_recorder='+key+'; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200');return
                if self.path=='/api/pair':
                    key=auth.pair(data.get('pair'),self.client_address[0])
                    if not key:self.reply(401,{'error':'配对码已过期或已使用，请在电脑重新生成'});return
                    self.reply(200,{'ok':True,'remember_days':7},'go2_recorder='+key+'; HttpOnly; SameSite=Strict; Path=/; Max-Age=604800');return
                if not auth.authorized(self.headers.get('Cookie')):
                    self.reply(401,{'error':'Login required'});return
                if self.path=='/api/pairing':
                    from pairing_qr import svg
                    base='https://192.168.40.55:18890/'
                    link=base+'#pair='+auth.pairing()
                    self.reply(200,{'url':link,'svg':svg(link),'expires_seconds':90});return
                if self.path=='/api/logout':
                    auth.logout(self.headers.get('Cookie'));self.reply(200,{'ok':True},'go2_recorder=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0');return
                if self.path=='/api/tasks':result=recorder.tasks.create(data)
                elif re.fullmatch(r'/api/tasks/task-[a-f0-9]{16}/start',self.path):result=recorder.start_task(self.path.split('/')[3])
                elif self.path=='/api/start': result=recorder.start(data.get('label',''),data.get('task'),source_check=recorder.preflight_source())
                elif self.path=='/api/stop': result=recorder.stop()
                else: self.reply(404,{'error':'Not found'}); return
                self.reply(200,result)
            except (ValueError,TypeError,AttributeError) as exc: self.reply(409,{'error':str(exc)})
    return Handler

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--host',default='127.0.0.1',choices=['127.0.0.1']); p.add_argument('--port',type=int,default=18889)
    p.add_argument('--data',default=str(Path(__file__).parent/'sessions'))
    p.add_argument('--storage',help='Mounted external directory for new session payloads')
    p.add_argument('--points-poll-hz',type=float,default=10)
    args=p.parse_args()
    recorder=Recorder(args.data,communication=Path(__file__).with_name('communication-required').exists(),
        storage=args.storage,points_poll_hz=args.points_poll_hz); auth=Auth(Path(__file__).parent/'access-token')
    server=ThreadingHTTPServer((args.host,args.port),handler(recorder,auth))
    Path(__file__).with_name('recorder.pid').write_text(str(os.getpid())+'\n')
    recorder.recover_interrupted()
    recorder.start_monitor()
    def terminate(signum,frame):
        threading.Thread(target=server.shutdown,daemon=True).start()
    signal.signal(signal.SIGTERM,terminate)
    print('Preview recorder listening on %s:%d; idle until Start' % (args.host,args.port),flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        recorder.monitor_stop.set()
        if recorder.monitor_thread:recorder.monitor_thread.join(timeout=3)
        recorder.stop(); server.server_close()
