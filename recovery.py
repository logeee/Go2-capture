"""Fixed-scope recovery for the GO2 capture pipeline.

This process may restart only the viewer and recorder systemd units. It never
accepts service names or shell commands from the browser and never calls robot
motion APIs.
"""
import http.cookiejar
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.request


ROOT=Path('/home/unitree/go2-preview-recorder')
RUN=Path('/run/go2-capture-recovery')
STATUS=RUN/'status.json'
LOCK=RUN/'lock'
VIEWER='go2-sensor-viewer.service'
RECORDER='go2-preview-recorder.service'
ALLOWED_SERVICES={VIEWER,RECORDER}
TOTAL_TIMEOUT_SECONDS=90


class Backend:
    def __init__(self,root=ROOT):
        self.base='http://127.0.0.1:18889'
        token=(Path(root)/'access-token').read_text().strip()
        jar=http.cookiejar.CookieJar()
        self.http=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(jar))
        request=urllib.request.Request(self.base+'/api/login',data=json.dumps({'token':token}).encode(),headers={'Content-Type':'application/json'})
        self.http.open(request,timeout=5).read()

    def json(self,path,data=None,timeout=15):
        headers={}
        body=None
        if data is not None:
            headers={'Content-Type':'application/json','Origin':self.base}
            body=json.dumps(data).encode()
        try:
            with self.http.open(urllib.request.Request(self.base+path,data=body,headers=headers),timeout=timeout) as response:
                value=json.load(response)
                if response.status!=200:raise RuntimeError(value.get('error','Recorder request failed'))
                return value
        except urllib.error.HTTPError as exc:
            try:message=json.load(exc).get('error','Recorder request failed')
            except (ValueError,AttributeError):message='Recorder request failed'
            raise RuntimeError(message) from exc


def viewer_status():
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open('http://127.0.0.1:18888/api/status',timeout=4) as response:
        return json.load(response)


def service_action(action,service):
    if action not in ('start','restart') or service not in ALLOWED_SERVICES:
        raise ValueError('Unsupported service action')
    result=subprocess.run(['/usr/bin/systemctl',action,service],stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=35)
    if result.returncode:
        raise RuntimeError('%s %s failed: %s' % (action,service,result.stdout[-500:]))


def write_status(value,path=STATUS):
    path.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    os.chmod(temp,0o644);os.replace(str(temp),str(path))


class RecoveryController:
    def __init__(self,backend_factory=Backend,viewer_reader=viewer_status,
            service_runner=service_action,status_writer=write_status,
            monotonic=time.monotonic,monotonic_ns=time.monotonic_ns,sleep=time.sleep,
            boot_id_reader=lambda:Path('/proc/sys/kernel/random/boot_id').read_text().strip()):
        self.backend_factory=backend_factory;self.viewer_reader=viewer_reader
        self.service_runner=service_runner;self.status_writer=status_writer
        self.monotonic=monotonic;self.monotonic_ns=monotonic_ns;self.sleep=sleep
        self.boot_id_reader=boot_id_reader;self.started_session=None
        self.status={'state':'running','step':'starting','message':'正在准备恢复采集系统',
            'started_monotonic_ns':self.monotonic_ns(),'boot_id':self.boot_id_reader()}

    def update(self,step,message,**extra):
        self.status.update(state='running',step=step,message=message,**extra)
        self.status_writer(dict(self.status))

    def remaining(self,deadline):
        value=deadline-self.monotonic()
        if value<=0:raise TimeoutError('Recovery exceeded %d seconds' % TOTAL_TIMEOUT_SECONDS)
        return value

    def wait_viewer(self,deadline):
        previous=None;advances=0
        while self.remaining(deadline)>0:
            try:
                status=self.viewer_reader();video=(status.get('video') or {}).get('frames')
                points=(status.get('lidar') or {}).get('point_version')
                current=(video,points)
                valid=status.get('connected') is True and isinstance(video,int) and isinstance(points,int)
                if valid and previous and video>previous[0] and points>previous[1]:advances+=1
                elif valid:advances=0
                if valid:previous=current
                if advances>=2:return {'video_frames':video,'point_version':points}
            except (OSError,ValueError,KeyError,urllib.error.URLError):
                advances=0
            self.sleep(1)
        raise TimeoutError('Viewer video/point cloud did not advance')

    def wait_recorder(self,deadline):
        last=None
        while self.remaining(deadline)>0:
            try:
                backend=self.backend_factory()
                last=backend.json('/api/status',timeout=min(5,self.remaining(deadline)))
                if (last.get('source_readiness') or {}).get('state')=='ready':return backend,last
            except (OSError,ValueError,RuntimeError,urllib.error.URLError):pass
            self.sleep(1)
        raise TimeoutError('Recorder did not become ready: %r' % ((last or {}).get('source_readiness'),))

    def wait_recording_progress(self,backend,session_id,deadline):
        last=None
        while self.remaining(deadline)>0:
            last=(backend.json('/api/status').get('session') or {})
            if last.get('id')!=session_id:raise RuntimeError('Unexpected active session')
            if last.get('state')!='recording':raise RuntimeError(last.get('last_error') or 'New session stopped unexpectedly')
            if last.get('video',0)>0 and last.get('points',0)>0:return last
            self.sleep(1)
        raise TimeoutError('New session did not receive video and point cloud data')

    def start_task(self,backend,task_id,deadline):
        transient=('不能开始采集','不能作为新数据采集','无法读取数据源')
        last=None
        while self.remaining(deadline)>0:
            try:return backend.json('/api/tasks/'+task_id+'/start',{})
            except RuntimeError as exc:
                last=str(exc)
                if not any(text in last for text in transient):raise
            self.sleep(1)
        raise TimeoutError('New session preflight did not become ready: '+str(last))

    def run(self):
        deadline=self.monotonic()+TOTAL_TIMEOUT_SECONDS
        backend=None
        self.status_writer(dict(self.status))
        try:
            self.update('stopping','正在停止并封存当前采集')
            try:
                backend=self.backend_factory();current=backend.json('/api/status').get('session') or {}
                if current.get('state')=='recording':backend.json('/api/stop',{})
            except (OSError,ValueError,RuntimeError,urllib.error.URLError):
                backend=None

            self.update('restarting_viewer','正在重启视频、点云和通信接入服务')
            self.service_runner('restart',VIEWER)
            progress=self.wait_viewer(deadline)
            self.update('restarting_recorder','视频和点云已恢复，正在重启录制服务',viewer=progress)
            self.service_runner('restart',RECORDER)

            backend,_=self.wait_recorder(deadline)
            self.update('starting_new_session','数据源检查通过，正在创建新任务')
            task=backend.json('/api/tasks',{'name':'恢复后采集 '+time.strftime('%Y-%m-%d %H:%M:%S'),
                'notes':'automatic capture pipeline recovery'})
            session=self.start_task(backend,task['id'],deadline)
            self.started_session=session.get('id')
            if not self.started_session:raise RuntimeError('Recorder did not return a session ID')
            progress=self.wait_recording_progress(backend,self.started_session,deadline)
            self.status.update(state='succeeded',step='complete',message='采集系统已恢复并开始新任务',
                session_id=self.started_session,video=progress.get('video',0),points=progress.get('points',0),
                finished_monotonic_ns=self.monotonic_ns())
            self.status_writer(dict(self.status));return dict(self.status)
        except Exception as exc:
            if backend is not None and self.started_session:
                try:backend.json('/api/stop',{})
                except Exception:pass
            try:self.service_runner('start',RECORDER)
            except Exception:pass
            self.status.update(state='failed',message='恢复失败：%s' % str(exc)[:300],
                finished_monotonic_ns=self.monotonic_ns())
            self.status_writer(dict(self.status));raise


def main():
    import fcntl
    if os.geteuid()!=0:raise RuntimeError('root required')
    RUN.mkdir(mode=0o755,parents=True,exist_ok=True)
    with LOCK.open('a+') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        RecoveryController().run()


if __name__=='__main__':main()
