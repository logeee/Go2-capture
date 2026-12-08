"""Owner-only recording gate. Never subscribes, sends, or opens a robot connection."""
import atexit
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import socketserver
import threading
import time
import uuid

ROOT=Path(__file__).resolve().parent.parent
file=Path(__file__).with_name('ingress_mirror.py')
if hashlib.sha256(file.read_bytes()).hexdigest()!=os.environ.get('GO2_MIRROR_SHA256'):
    raise ValueError('Mirror dependency hash mismatch')
spec=importlib.util.spec_from_file_location('go2_passive_mirror',str(file))
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)

class PassiveCapture:
    def __init__(self,root=ROOT,serve=True):
        self.root=Path(root);self.lock=threading.RLock();self.mirror=None
        self.last=None;self.sid=None;self.closed=False;self.stream_id=uuid.uuid4().hex
        if serve:
            address=self.root/'passive-capture.sock'
            if address.exists():
                with socket.socket(socket.AF_UNIX) as check:
                    try:check.connect(str(address))
                    except ConnectionRefusedError:address.unlink()
                    else:raise RuntimeError('Capture socket already active')
            owner=self
            class Handler(socketserver.StreamRequestHandler):
                def handle(self):
                    self.request.settimeout(5)
                    try:
                        line=self.rfile.readline(8193)
                        if len(line)>8192:raise ValueError('Request too large')
                        q=json.loads(line);op=q.get('op')
                        if op=='status':value=owner.snapshot()
                        elif op=='start':value=owner.start(q.get('session_id'),q.get('duration_seconds',120))
                        elif op=='stop':value=owner.stop(q.get('reason','operator_stop'),q.get('session_id'))
                        else:raise ValueError('Unsupported operation')
                        answer={'ok':True,'result':value}
                    except Exception as e:answer={'ok':False,'error':str(e)}
                    self.wfile.write(json.dumps(answer).encode()+b'\n')
            class Server(socketserver.ThreadingUnixStreamServer):daemon_threads=True
            self.server=Server(str(address),Handler);os.chmod(address,0o600)
            threading.Thread(target=self.server.serve_forever,daemon=True).start()
            threading.Thread(target=self.watch,daemon=True).start();atexit.register(self.shutdown)

    def snapshot(self):
        with self.lock:return {'active':self.mirror is not None,'session_id':self.sid,
            'mirror':self.mirror.snapshot() if self.mirror else None,'last_capture':self.last,
            'source':'existing viewer receive callback before local sampling',
            'battery_percent':None,'raw_imu_verified':False}

    def start(self,sid,seconds=0):
        if not isinstance(sid,str) or not re.fullmatch(r'[0-9]{8}T[0-9]{6}-[a-f0-9]{8}',sid):raise ValueError('Invalid session ID')
        if isinstance(seconds,bool) or not isinstance(seconds,(int,float)) or not 0<=seconds<=3600:raise ValueError('Duration must be 0..3600 seconds; zero means manual stop')
        with self.lock:
            if self.mirror:raise ValueError('Communication capture already active')
            path=self.root/'sessions'/sid
            if not (path/'manifest.json').is_file():raise ValueError('Session not found')
            if (path/'communication').exists():raise ValueError('Capture already exists')
            if shutil.disk_usage(path).free<1024**3:raise ValueError('Low disk space')
            self.sid=sid;self.path=path/'communication';self.deadline=time.monotonic()+seconds if seconds else None
            self.mirror=mod.Mirror(mod.DeferredDiskSink(self.path),max_seconds=seconds)
            self.last=None;return self.snapshot()

    def stop(self,reason='operator_stop',sid=None):
        with self.lock:
            if sid is not None and self.sid!=sid:raise ValueError('Session mismatch')
            mirror=self.mirror
            if mirror is None:return self.snapshot()
            self.mirror=None
            joined=mirror.close(5)
            self.last={'session_id':self.sid,'reason':str(reason)[:160],
                'writer_joined':joined,'mirror':mirror.snapshot(),
                'scope':'complete retained WebRTC messages, not raw laser returns',
                'battery_percent':None,'sensor_synchronization_verified':False}
            if self.path.is_dir():(self.path/'control.json').write_text(json.dumps(self.last,indent=2))
            return self.snapshot()

    def watch(self):
        while not self.closed:
            time.sleep(.5)
            try:
                with self.lock:
                    if not self.mirror:continue
                    state=self.mirror.snapshot()
                    reason=('duration_limit' if self.deadline is not None and time.monotonic()>=self.deadline else
                        'low_disk_space' if shutil.disk_usage(self.root).free<1024**3 else
                        'mirror_failed_or_closed' if state['sink_failed'] or state['closed'] else None)
                    if reason:self.stop(reason)
            except Exception:
                try:self.stop('monitor_error')
                except Exception:pass

    def new_stream(self):
        self.stream_id=uuid.uuid4().hex;return self.stream_id
    def observe_message(self,*args):
        with self.lock:
            if self.mirror:return self.mirror.observe_message(*args)
    def video_ticket(self,*args):
        with self.lock:
            if self.mirror:return self.mirror.video_ticket(*args)
    def observe_video(self,*args):
        with self.lock:
            if self.mirror:return self.mirror.observe_video(*args)
    def shutdown(self):
        self.closed=True;self.stop('viewer_shutdown')
        self.server.shutdown();self.server.server_close()

def from_environment():return PassiveCapture() if os.environ.get('GO2_INGRESS_ENABLE')=='1' else None
