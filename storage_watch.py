"""Retry dynamic storage discovery and recover the idle recorder after hotplug."""
import subprocess


STORAGE = 'go2-capture-storage.service'
RECORDER = 'go2-preview-recorder.service'


def run(command, timeout=40):
    return subprocess.run(command, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        timeout=timeout)


def active(service, runner=run):
    return runner(['/usr/bin/systemctl', 'is-active', '--quiet', service], timeout=5).returncode == 0


def recover(runner=run):
    if active(RECORDER, runner):
        return 'recorder_already_active'
    if not active(STORAGE, runner):
        result = runner(['/usr/bin/systemctl', 'start', STORAGE], timeout=40)
        if result.returncode:
            return 'storage_unavailable'
    result = runner(['/usr/bin/systemctl', 'start', RECORDER], timeout=40)
    if result.returncode:
        raise RuntimeError((result.stdout or 'recorder start failed')[-500:])
    return 'recorder_started'


if __name__ == '__main__':
    print(recover(), flush=True)
