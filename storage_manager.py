"""Select the one attached external capture disk and mount it predictably.

The selector intentionally does not bind the recorder to a filesystem UUID.
Each run discovers the currently attached USB mass-storage device.  The
internal NVMe and small USB devices (for example Wi-Fi installer media) are
never candidates.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


TARGET = Path('/mnt/go2-capture')
STATE = Path('/run/go2-capture-storage/state.json')
DATA_DIR = Path('GO2-Capture/sessions')
MINIMUM_BYTES = 100 * 1024 ** 3
SUPPORTED_FILESYSTEMS = {'exfat', 'ext4'}


class StorageError(RuntimeError):
    pass


def _completed(command, timeout=15):
    return subprocess.run(command, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        timeout=timeout)


def read_block_devices(runner=_completed):
    command = ['/usr/bin/lsblk', '-J', '-b', '-p', '-o',
        'NAME,PATH,TYPE,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINT,TRAN,PKNAME']
    result = runner(command)
    if result.returncode:
        raise StorageError('无法读取外置硬盘信息')
    try:
        value = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        raise StorageError('外置硬盘信息格式错误') from exc
    if not isinstance(value.get('blockdevices'), list):
        raise StorageError('外置硬盘信息不完整')
    return value['blockdevices']


def _walk(devices, inherited_transport=None):
    for device in devices:
        transport = device.get('tran') or inherited_transport
        current = dict(device)
        current['_transport'] = transport
        yield current
        yield from _walk(device.get('children') or [], transport)


def eligible_devices(devices):
    """Return supported filesystems on large USB disks, never the system disk."""
    result = []
    for device in _walk(devices):
        if device.get('_transport') != 'usb':
            continue
        if device.get('type') not in ('part', 'disk'):
            continue
        if not isinstance(device.get('size'), int) or device['size'] < MINIMUM_BYTES:
            continue
        filesystem = (device.get('fstype') or '').lower()
        if filesystem not in SUPPORTED_FILESYSTEMS:
            continue
        if not str(device.get('path') or '').startswith('/dev/'):
            continue
        result.append(device)
    return result


class StorageManager:
    def __init__(self, runner=_completed, target=TARGET, state=STATE,
                 uid=1000, gid=1000, sleep=time.sleep):
        self.runner = runner
        self.target = Path(target)
        self.state = Path(state)
        self.uid = uid
        self.gid = gid
        self.sleep = sleep

    def run(self, command, timeout=15, message='外置硬盘操作失败'):
        result = self.runner(command, timeout=timeout)
        if result.returncode:
            detail = (result.stdout or '').strip().splitlines()
            raise StorageError(message + (('：' + detail[-1]) if detail else ''))
        return (result.stdout or '').strip()

    def current_source(self):
        mounted = self.runner(['/usr/bin/mountpoint', '-q', str(self.target)])
        if mounted.returncode != 0:
            return None
        result = self.runner(['/usr/bin/findmnt', '-n', '-o', 'SOURCE',
            '--mountpoint', str(self.target)])
        return (result.stdout or '').strip() if result.returncode == 0 else None

    @staticmethod
    def source_matches(source, device):
        if not source:
            return False
        # A bind mount may be reported as /dev/sda1[/].
        return source == device or source.startswith(device + '[')

    def choose(self, wait_seconds=0):
        deadline = time.monotonic() + max(0, wait_seconds)
        while True:
            candidates = eligible_devices(read_block_devices(self.runner))
            if candidates:
                break
            if time.monotonic() >= deadline:
                raise StorageError('未检测到外置大容量采集硬盘，请检查硬盘、拓展坞和供电')
            self.sleep(1)
        if len(candidates) > 1:
            names = '、'.join(item['path'] for item in candidates)
            raise StorageError('检测到多块外置采集硬盘（%s），请只保留一块后重试' % names)
        return candidates[0]

    def mount(self, candidate):
        device = candidate['path']
        self.target.mkdir(mode=0o755, parents=True, exist_ok=True)
        source = self.current_source()
        if source:
            if not self.source_matches(source, device):
                raise StorageError('%s 已被其他设备占用，请停止采集并检查挂载' % self.target)
            return 'existing'

        existing = candidate.get('mountpoint')
        if existing and existing != str(self.target):
            source_path = Path(existing)
            if not source_path.is_dir():
                raise StorageError('外置硬盘的现有挂载目录不可用')
            self.run(['/usr/bin/mount', '--bind', str(source_path), str(self.target)],
                message='无法绑定外置硬盘')
            return 'bind'

        command = ['/usr/bin/mount', '-t', candidate['fstype']]
        if candidate['fstype'] == 'exfat':
            command += ['-o', 'rw,nosuid,nodev,uid=%d,gid=%d,fmask=0022,dmask=0022' %
                (self.uid, self.gid)]
        else:
            command += ['-o', 'rw,nosuid,nodev']
        command += [device, str(self.target)]
        self.run(command, timeout=25, message='无法挂载外置采集硬盘')
        return 'direct'

    def prepare(self, candidate):
        directory = self.target / DATA_DIR
        directory.mkdir(mode=0o755, parents=True, exist_ok=True)
        if candidate['fstype'] == 'ext4':
            os.chown(self.target / 'GO2-Capture', self.uid, self.gid)
            os.chown(directory, self.uid, self.gid)
        self.run(['/usr/sbin/runuser', '-u', 'unitree', '--', '/usr/bin/test',
            '-w', str(directory)], message='采集硬盘不可写')
        return directory

    def write_state(self, candidate, mode, directory):
        value = {
            'state': 'ready',
            'device': candidate['path'],
            'filesystem': candidate['fstype'],
            'label': candidate.get('label'),
            'uuid_observed': candidate.get('uuid'),
            'selection': 'dynamic_usb_mass_storage',
            'mount_mode': mode,
            'path': str(directory),
            'size_bytes': candidate['size'],
            'free_bytes': shutil.disk_usage(directory).free,
        }
        self.state.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        temporary = self.state.with_suffix('.tmp')
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8')
        os.chmod(temporary, 0o644)
        os.replace(str(temporary), str(self.state))
        return value

    def ensure(self, wait_seconds=0):
        candidate = self.choose(wait_seconds)
        mode = self.mount(candidate)
        directory = self.prepare(candidate)
        return self.write_state(candidate, mode, directory)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['ensure'])
    parser.add_argument('--wait', type=int, default=0)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('STORAGE_ERROR: root required')
    try:
        value = StorageManager().ensure(wait_seconds=args.wait)
    except StorageError as exc:
        print('STORAGE_ERROR: ' + str(exc), file=sys.stderr, flush=True)
        raise SystemExit(2)
    print(json.dumps(value, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
