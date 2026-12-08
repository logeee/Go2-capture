"""Capture-only HTTP gateway for the approved WPA2-isolated interface.

Wi-Fi membership and the scoped INPUT rules are the operator authentication
boundary. The existing backend credential stays on the device/loopback.
"""
import argparse,hashlib,hmac,ipaddress,json,re,stat,subprocess,threading,time,urllib.request,urllib.error
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
SID=r'[0-9]{8}T[0-9]{6}-[a-f0-9]{8}'
def trial_owned(session,cfg):
    return bool(session and session.get('boot_id')==cfg.get('trial_boot_id') and
        isinstance(session.get('started_monotonic_ns'),int) and
        session['started_monotonic_ns']>=cfg.get('trial_started_monotonic_ns',float('inf')) and
        (session.get('task') or {}).get('notes')==cfg.get('trial_prefix'))
GET=re.compile(r'^/(?:api/status|api/recovery/status|api/preview\.jpg(?:\?v=[0-9]+)?|api/quality/'+SID+r'|export/'+SID+r')$')
POST=re.compile(r'^/api/(?:tasks|tasks/task-[a-f0-9]{16}/start|start|stop|recover)$')
RECOVERY_STATUS=Path('/run/go2-capture-recovery/status.json')
RECOVERY_COMMAND=['/usr/bin/sudo','-n','/usr/bin/systemctl','start','--no-block','go2-capture-recovery.service']

class Backend:
    def __init__(self,root,timeout=15):
        self.root=Path(root);self.base='http://127.0.0.1:18889';self.cookie=None;self.deadline=0;self.lock=threading.Lock()
        self.timeout=timeout
        self.http=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def credential(self):return (self.root/'access-token').read_text().strip()
    def cookie_value(self,force=False):
        with self.lock:
            if force or not self.cookie or time.monotonic()>self.deadline:
                q=urllib.request.Request(self.base+'/api/login',data=json.dumps({'token':self.credential()}).encode(),headers={'Content-Type':'application/json'})
                with self.http.open(q,timeout=min(5,self.timeout)) as f:self.cookie=f.headers['Set-Cookie'].split(';',1)[0];f.read()
                self.deadline=time.monotonic()+1800
            return self.cookie
    def open(self,path,data=None):
        for attempt in range(2):
            headers={'Host':'127.0.0.1:18889','Cookie':self.cookie_value(force=attempt>0)}
            if data is not None:headers.update({'Content-Type':'application/json','Origin':self.base})
            try:return self.http.open(urllib.request.Request(self.base+path,data=data,headers=headers),timeout=self.timeout)
            except urllib.error.HTTPError as e:
                if e.code!=401 or attempt:return e
                e.close()
    def json(self,path,data=None):
        with self.open(path,json.dumps(data).encode() if data is not None else None) as f:
            value=json.load(f)
            if f.status!=200:raise ValueError(value.get('error','Backend unavailable'))
            return value

def reported_battery(root,session):
    if not session or not re.fullmatch(SID,session.get('id','')):return None
    if session.get('boot_id')!=Path('/proc/sys/kernel/random/boot_id').read_text().strip():return None
    folder=Path(root)/'sessions'/session['id']/'communication'
    for index in sorted(folder.glob('segment-*.jsonl'),reverse=True)[:2]:
        with index.open('rb') as f:f.seek(max(0,index.stat().st_size-65536));lines=f.read().splitlines()
        with index.with_suffix('.bin').open('rb') as payload:
            for line in reversed(lines):
                try:
                    row=json.loads(line)
                    if row.get('topic')!='rt/lf/lowstate' or row['length']>262144:continue
                    payload.seek(row['offset']);body=payload.read(row['length'])
                    if hashlib.sha256(body).hexdigest()!=row['payload_sha256']:continue
                    value=json.loads(body)['data']['bms_state']['soc']
                    if isinstance(value,bool) or not isinstance(value,(int,float)) or not 0<=value<=100:continue
                    return {'soc':value,'age_seconds':max(0,(time.monotonic_ns()-row['received_monotonic_ns'])/1e9),'source':'saved lowstate BMS report'}
                except (ValueError,KeyError,TypeError):continue
    return None

class CaptureAccess:
    def __init__(self,config):
        self.config=config;self.backend=Backend(config['project'],timeout=config.get('backend_timeout_seconds',15));self.low_battery=False;self.halt=threading.Event()
        self.recovery_lock=threading.Lock();self.recovery_requested_at=0
    def recovery_status(self):
        try:
            info=RECOVERY_STATUS.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode & 0o022:
                raise OSError('unsafe recovery status file')
            value=json.loads(RECOVERY_STATUS.read_text(encoding='utf-8'))
            if not isinstance(value,dict) or value.get('state') not in ('running','succeeded','failed'):
                raise ValueError('invalid recovery status')
            return value
        except FileNotFoundError:
            return {'state':'idle','step':'idle','message':'尚未执行系统恢复'}
        except (OSError,ValueError,json.JSONDecodeError):
            return {'state':'unavailable','step':'status_error','message':'恢复状态文件不可用'}
    def start_recovery(self):
        with self.recovery_lock:
            if self.config.get('trial_prefix'):
                raise PermissionError('临时试验模式不允许系统恢复')
            current=self.recovery_status()
            if current.get('state')=='running':return current
            if time.monotonic()-self.recovery_requested_at<10:
                return {'state':'running','step':'requested','message':'恢复请求已提交'}
            result=subprocess.run(RECOVERY_COMMAND,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,text=True,timeout=8,env={'PATH':'/usr/bin:/bin','LANG':'C'})
            if result.returncode:
                raise RuntimeError('恢复服务未能启动')
            self.recovery_requested_at=time.monotonic()
            return {'state':'running','step':'requested','message':'恢复请求已提交'}
    def status(self):
        d=self.backend.json('/api/status');s=d.get('session')
        try:d['battery']=reported_battery(self.config['project'],s)
        except OSError:d['battery']=None
        recovery=self.recovery_status()
        healthy=(d.get('storage_external') is True and
            (d.get('source_readiness') or {}).get('state')=='ready')
        if recovery.get('state')=='failed' and healthy:
            recovery={'state':'idle','step':'healthy_after_previous_failure',
                'message':'系统已恢复正常'}
        d['battery_stop']=self.low_battery;d['recovery']=recovery;return d
    def watch(self):
        while not self.halt.wait(5):
            try:
                d=self.status();b=d.get('battery');s=d.get('session') or {}
                if b and b['age_seconds']<=10 and b['soc']<=20:
                    self.low_battery=True
                    if s.get('state')=='recording' and (not self.config.get('trial_prefix') or trial_owned(s,self.config)):
                        self.backend.json('/api/stop',{})
                        p=Path(self.config['project'])/'sessions'/s['id']/'control-events.jsonl'
                        with p.open('a') as f:f.write(json.dumps({'event':'capture_stopped_low_reported_battery','soc':b['soc'],'received_monotonic_ns':time.monotonic_ns()})+'\n')
            except Exception:pass

def handler(access):
    cfg=access.config;network=ipaddress.ip_network(cfg['network']);public=cfg['public_origin'];host=cfg['address']
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()
        def log_message(self,*args):pass
        def headers_for(self,code,kind,length=None,disposition=None):
            self.send_response(code);self.send_header('Content-Type',kind)
            if length is not None:self.send_header('Content-Length',str(length))
            if disposition:self.send_header('Content-Disposition',disposition)
            self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('X-Frame-Options','DENY');self.send_header('Referrer-Policy','no-referrer');self.send_header('Connection','close');self.end_headers()
        def json_reply(self,code,value):
            b=json.dumps(value,ensure_ascii=False).encode();self.headers_for(code,'application/json; charset=utf-8',len(b));self.wfile.write(b)
        def allowed(self):
            ready=Path(cfg['ready_file'])
            if not ready.is_file() or ready.stat().st_uid!=0:return False
            peer=ipaddress.ip_address(self.client_address[0])
            if peer.is_loopback:
                return hmac.compare_digest(self.headers.get('X-Go2-Local-Diagnostic',''),access.backend.credential())
            return peer in network and str(peer)!=host
        def do_GET(self):self.proxy()
        def do_POST(self):self.proxy()
        def proxy(self):
            started=False
            try:
                if not self.allowed():self.json_reply(403,{'error':'仅限已连接专用热点的采集人员'});return
                if self.headers.get('Host') not in (host,host+':80',host+':18891'):self.json_reply(400,{'error':'Unexpected Host'});return
                if self.headers.get('Origin') not in (None,public,public+':18891') or self.headers.get('Sec-Fetch-Site')=='cross-site':self.json_reply(403,{'error':'Cross-origin request rejected'});return
                if self.command=='GET' and self.path in ('/','/app.js'):
                    p=Path(cfg['project'])/('hotspot.html' if self.path=='/' else 'hotspot.js');b=p.read_bytes();self.headers_for(200,('text/html' if self.path=='/' else 'text/javascript')+'; charset=utf-8',len(b));self.wfile.write(b);return
                if not (GET.fullmatch(self.path) if self.command=='GET' else POST.fullmatch(self.path)):
                    self.json_reply(404,{'error':'Not found'});return
                if self.command=='GET' and self.path=='/api/recovery/status':
                    self.json_reply(200,access.recovery_status());return
                data=None
                if self.command=='POST':
                    if self.headers.get('Content-Type','').split(';')[0]!='application/json':self.json_reply(415,{'error':'JSON required'});return
                    n=int(self.headers.get('Content-Length','0'))
                    if not 0<=n<=8192:self.json_reply(413,{'error':'Request too large'});return
                    data=self.rfile.read(n);json.loads(data)
                    if access.low_battery and self.path.endswith('/start'):self.json_reply(409,{'error':'BMS 上报低电，已停止采集，请更换电池'});return
                if self.command=='POST' and self.path=='/api/recover':
                    if data not in (b'',b'{}'):
                        value=json.loads(data)
                        if value!={}:self.json_reply(400,{'error':'Recovery request must be empty'});return
                    try:self.json_reply(202,access.start_recovery())
                    except PermissionError as e:self.json_reply(403,{'error':str(e)})
                    except (OSError,RuntimeError,subprocess.SubprocessError):self.json_reply(503,{'error':'恢复服务未能启动'})
                    return
                if self.path=='/api/status':self.json_reply(200,access.status());return
                if cfg.get('trial_prefix') and self.command=='POST':
                    value=json.loads(data)
                    if not isinstance(value,dict):self.json_reply(400,{'error':'JSON object required'});return
                    if self.path=='/api/tasks':
                        value['notes']=cfg['trial_prefix']
                        self.json_reply(200,access.backend.json(self.path,value));return
                    if self.path=='/api/start':self.json_reply(403,{'error':'Use a task created in this trial'});return
                    if self.path.endswith('/start'):
                        task_id=self.path.split('/')[3]
                        tasks=access.backend.json('/api/status').get('tasks',[])
                        if not any(t.get('id')==task_id and t.get('notes')==cfg['trial_prefix'] for t in tasks):
                            self.json_reply(403,{'error':'Task does not belong to this trial'});return
                    if self.path=='/api/stop' and not trial_owned(access.backend.json('/api/status').get('session'),cfg):
                        self.json_reply(409,{'error':'No active session owned by this trial'});return
                with access.backend.open(self.path,data) as upstream:
                    self.headers_for(upstream.status,upstream.headers.get('Content-Type','application/octet-stream'),upstream.headers.get('Content-Length'),upstream.headers.get('Content-Disposition'));started=True
                    while True:
                        block=upstream.read(65536)
                        if not block:break
                        self.wfile.write(block)
            except (BrokenPipeError,ConnectionResetError):pass
            except (OSError,ValueError,urllib.error.URLError):
                try:
                    if not started:self.json_reply(503,{'error':'采集服务暂未就绪，请稍后重试；关闭网页不会主动停止机载录制'})
                except OSError:pass
    return Handler

def main(config):
    cfg=json.loads(Path(config).read_text());assert cfg['address']=='192.168.50.1' and cfg['network']=='192.168.50.0/24'
    access=CaptureAccess(cfg);threading.Thread(target=access.watch,daemon=True).start()
    server=ThreadingHTTPServer((cfg['address'],18891),handler(access))
    try:server.serve_forever()
    finally:access.halt.set();server.server_close()
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('config');main(p.parse_args().config)
