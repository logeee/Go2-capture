"""Fixed-scope recovery for the GO2 capture pipeline.

The browser can only start this fixed workflow. It cannot select service
names, pass shell commands, or reach robot motion APIs.
"""
import http.cookiejar
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.request


ROOT = Path('/home/unitree/go2-preview-recorder')
RUN = Path('/run/go2-capture-recovery')
STATUS = RUN / 'status.json'
LOCK = RUN / 'lock'
STORAGE = 'go2-capture-storage.service'
VIEWER = 'go2-sensor-viewer.service'
RECORDER = 'go2-preview-recorder.service'
HOTSPOT = 'go2-comfast-ap-boot.service'
ALLOWED_SERVICES = {STORAGE, VIEWER, RECORDER, HOTSPOT}
TOTAL_TIMEOUT_SECONDS = 130


class Backend:
    def __init__(self, root=ROOT):
        self.base = 'http://127.0.0.1:18889'
        token = (Path(root) / 'access-token').read_text().strip()
        jar = http.cookiejar.CookieJar()
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(jar))
        request = urllib.request.Request(self.base + '/api/login',
            data=json.dumps({'token': token}).encode(),
            headers={'Content-Type': 'application/json'})
        self.http.open(request, timeout=5).read()

    def json(self, path, data=None, timeout=15):
        headers = {}
        body = None
        if data is not None:
            headers = {'Content-Type': 'application/json', 'Origin': self.base}
            body = json.dumps(data).encode()
        try:
            request = urllib.request.Request(self.base + path, data=body, headers=headers)
            with self.http.open(request, timeout=timeout) as response:
                value = json.load(response)
                if response.status != 200:
                    raise RuntimeError(value.get('error', 'Recorder request failed'))
                return value
        except urllib.error.HTTPError as exc:
            try:
                message = json.load(exc).get('error', 'Recorder request failed')
            except (ValueError, AttributeError):
                message = 'Recorder request failed'
            raise RuntimeError(message) from exc


def viewer_status():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open('http://127.0.0.1:18888/api/status', timeout=4) as response:
        return json.load(response)


def hotspot_status():
    active = subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', HOTSPOT],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=4)
    if active.returncode:
        return False
    address = subprocess.run(['/usr/sbin/ip', '-j', 'addr', 'show', 'dev', 'wlan0'],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, timeout=4)
    radio = subprocess.run(['/usr/sbin/iw', 'dev', 'wlan0', 'info'],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, timeout=4)
    listener = subprocess.run(['/usr/bin/ss', '-H', '-ltn'],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, timeout=4)
    try:
        addresses = json.loads(address.stdout)
        has_address = any(item.get('local') == '192.168.50.1'
            for link in addresses for item in link.get('addr_info', []))
    except (TypeError, json.JSONDecodeError):
        has_address = False
    return (address.returncode == 0 and radio.returncode == 0 and
        listener.returncode == 0 and has_address and
        'type AP' in radio.stdout and 'ssid GO2-Capture' in radio.stdout and
        '192.168.50.1:18891' in listener.stdout)


def service_action(action, service):
    if action not in ('start', 'restart') or service not in ALLOWED_SERVICES:
        raise ValueError('Unsupported service action')
    result = subprocess.run(['/usr/bin/systemctl', action, service],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, timeout=40)
    if result.returncode:
        detail = result.stdout[-500:]
        if service == STORAGE:
            journal = subprocess.run(['/usr/bin/journalctl', '-u', STORAGE,
                '-n', '12', '--no-pager', '-o', 'cat'], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=8)
            lines = [line for line in journal.stdout.splitlines() if 'STORAGE_ERROR:' in line]
            if lines:
                detail = lines[-1].split('STORAGE_ERROR:', 1)[1].strip()
        raise RuntimeError(detail.strip() or ('%s %s failed' % (action, service)))


def write_status(value, path=STATUS):
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.chmod(temporary, 0o644)
    os.replace(str(temporary), str(path))


class RecoveryController:
    def __init__(self, backend_factory=Backend, viewer_reader=viewer_status,
            hotspot_reader=hotspot_status,
            service_runner=service_action, status_writer=write_status,
            monotonic=time.monotonic, monotonic_ns=time.monotonic_ns,
            sleep=time.sleep,
            boot_id_reader=lambda: Path('/proc/sys/kernel/random/boot_id').read_text().strip()):
        self.backend_factory = backend_factory
        self.viewer_reader = viewer_reader
        self.hotspot_reader = hotspot_reader
        self.service_runner = service_runner
        self.status_writer = status_writer
        self.monotonic = monotonic
        self.monotonic_ns = monotonic_ns
        self.sleep = sleep
        self.boot_id_reader = boot_id_reader
        self.started_session = None
        self.storage_ready = False
        self.status = {'state': 'running', 'step': 'starting',
            'message': '正在准备恢复采集系统',
            'started_monotonic_ns': self.monotonic_ns(),
            'boot_id': self.boot_id_reader()}

    def update(self, step, message, **extra):
        self.status.update(state='running', step=step, message=message, **extra)
        self.status_writer(dict(self.status))

    def remaining(self, deadline):
        value = deadline - self.monotonic()
        if value <= 0:
            raise TimeoutError('恢复超过 %d 秒' % TOTAL_TIMEOUT_SECONDS)
        return value

    def wait_viewer(self, deadline):
        previous = None
        advances = 0
        while self.remaining(deadline) > 0:
            try:
                status = self.viewer_reader()
                video = (status.get('video') or {}).get('frames')
                points = (status.get('lidar') or {}).get('point_version')
                current = (video, points)
                valid = status.get('connected') is True and isinstance(video, int) and isinstance(points, int)
                if valid and previous and video > previous[0] and points > previous[1]:
                    advances += 1
                elif valid:
                    advances = 0
                if valid:
                    previous = current
                if advances >= 2:
                    return {'video_frames': video, 'point_version': points}
            except (OSError, ValueError, KeyError, urllib.error.URLError):
                advances = 0
            self.sleep(1)
        raise TimeoutError('视频或点云没有持续更新')

    def wait_recorder(self, deadline):
        last = None
        while self.remaining(deadline) > 0:
            try:
                backend = self.backend_factory()
                last = backend.json('/api/status', timeout=min(5, self.remaining(deadline)))
                if (last.get('source_readiness') or {}).get('state') == 'ready':
                    return backend, last
            except (OSError, ValueError, RuntimeError, urllib.error.URLError):
                pass
            self.sleep(1)
        raise TimeoutError('录制服务未就绪：%r' % ((last or {}).get('source_readiness'),))

    def wait_hotspot(self, deadline):
        stable = 0
        while deadline - self.monotonic() > 0:
            try:
                stable = stable + 1 if self.hotspot_reader() else 0
            except (OSError, ValueError, subprocess.SubprocessError):
                stable = 0
            if stable >= 3:
                return
            self.sleep(1)
        raise TimeoutError('手机热点或采集网页没有恢复')

    def wait_recording_progress(self, backend, session_id, deadline):
        last = None
        while self.remaining(deadline) > 0:
            last = backend.json('/api/status').get('session') or {}
            if last.get('id') != session_id:
                raise RuntimeError('新采集任务状态不一致')
            if last.get('state') != 'recording':
                raise RuntimeError(last.get('last_error') or '新采集任务意外停止')
            if last.get('video', 0) > 0 and last.get('points', 0) > 0:
                return last
            self.sleep(1)
        raise TimeoutError('新采集任务未收到视频和点云')

    def start_task(self, backend, task_id, deadline):
        transient = ('不能开始采集', '不能作为新数据采集', '不具备数据采集', '无法读取数据源')
        last = None
        while self.remaining(deadline) > 0:
            try:
                return backend.json('/api/tasks/' + task_id + '/start', {})
            except RuntimeError as exc:
                last = str(exc)
                if not any(text in last for text in transient):
                    raise
            self.sleep(1)
        raise TimeoutError('采集源未就绪：' + str(last))

    def run(self):
        deadline = self.monotonic() + TOTAL_TIMEOUT_SECONDS
        backend = None
        self.status_writer(dict(self.status))
        try:
            self.update('stopping', '正在停止并封存当前采集')
            try:
                backend = self.backend_factory()
                current = backend.json('/api/status').get('session') or {}
                if current.get('state') == 'recording':
                    backend.json('/api/stop', {})
            except (OSError, ValueError, RuntimeError, urllib.error.URLError):
                backend = None

            self.update('checking_storage', '正在检查当前插入的外置采集硬盘')
            self.service_runner('restart', STORAGE)
            self.storage_ready = True

            self.update('restarting_viewer', '正在重启视频、点云和通信接入')
            self.service_runner('restart', VIEWER)
            progress = self.wait_viewer(deadline)
            self.update('restarting_recorder', '数据源已恢复，正在重启录制服务', viewer=progress)
            self.service_runner('restart', RECORDER)
            backend, _ = self.wait_recorder(deadline)

            # The hotspot supervisor deliberately refuses radio takeover while
            # a capture is active. Refresh it while the recorder is idle, and
            # require stable AP/address/gateway evidence before recording.
            self.update('restarting_hotspot', '正在刷新手机热点和网页入口')
            self.service_runner('restart', HOTSPOT)
            self.wait_hotspot(deadline)

            self.update('starting_new_session', '检查通过，正在创建新的采集任务')
            task = backend.json('/api/tasks', {'name': '恢复采集 ' + time.strftime('%Y-%m-%d %H:%M:%S'),
                'notes': 'automatic capture pipeline recovery'})
            session = self.start_task(backend, task['id'], deadline)
            self.started_session = session.get('id')
            if not self.started_session:
                raise RuntimeError('录制服务未返回任务编号')
            progress = self.wait_recording_progress(backend, self.started_session, deadline)

            self.status.update(state='succeeded', step='complete',
                message='采集系统已全部恢复并开始新采集',
                session_id=self.started_session, video=progress.get('video', 0),
                points=progress.get('points', 0),
                finished_monotonic_ns=self.monotonic_ns())
            self.status_writer(dict(self.status))
            return dict(self.status)
        except Exception as exc:
            if backend is not None and self.started_session:
                try:
                    backend.json('/api/stop', {})
                except Exception:
                    pass
            # Never start the recorder on internal storage. It may be left
            # idle only after the external storage check succeeded.
            if self.storage_ready:
                try:
                    self.service_runner('start', RECORDER)
                except Exception:
                    pass
            self.status.update(state='failed', message='恢复失败：%s' % str(exc)[:300],
                finished_monotonic_ns=self.monotonic_ns())
            self.status_writer(dict(self.status))
            raise


def main():
    import fcntl
    if os.geteuid() != 0:
        raise RuntimeError('root required')
    RUN.mkdir(mode=0o755, parents=True, exist_ok=True)
    with LOCK.open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        RecoveryController().run()


if __name__ == '__main__':
    main()
