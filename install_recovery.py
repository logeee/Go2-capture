"""Stage the reviewed one-click recovery feature on a GO2 capture host.

Run from /home/unitree/go2-preview-recorder as root during a maintenance
window. It installs files and reloads systemd, but deliberately does not
restart the hotspot, viewer or recorder.
"""
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess


SOURCE=Path(__file__).resolve().parent
PROJECT=Path('/home/unitree/go2-preview-recorder')
PROGRAM=Path('/opt/go2-capture')
GATEWAY=Path('/opt/go2-capture-ap/hotspot_gateway.py')
UNIT=Path('/etc/systemd/system/go2-capture-recovery.service')
RECORDER_UNIT=Path('/etc/systemd/system/go2-preview-recorder.service')
SUDOERS=Path('/etc/sudoers.d/go2-capture-recovery')
PIN_CONFIG=Path('/etc/go2-comfast-boot.json')
STORAGE_MOUNT=Path('/mnt/go2-capture')
BACKUPS=Path('/var/backups/go2-capture-recovery')


def checked(command):
    subprocess.run(command,check=True,stdin=subprocess.DEVNULL)


def backup_existing(target,backup):
    if target.exists():
        destination=backup/str(target).lstrip('/\\').replace(':','_')
        destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(target,destination)


def copy_with_backup(source,target,backup):
    backup_existing(target,backup)
    target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(source,target)


def main():
    if os.geteuid()!=0:
        raise RuntimeError('Run as root on the GO2 capture host')
    required=['recorder.py','recovery.py','hotspot_gateway.py','hotspot.html','hotspot.js',
        'index.html','ui.js',
        'go2-capture-recovery.service','go2-preview-recorder.service',
        'go2-capture-recovery.sudoers']
    for name in required:
        if not (SOURCE/name).is_file():raise FileNotFoundError(SOURCE/name)
    if not PROJECT.is_dir() or not GATEWAY.is_file() or not PIN_CONFIG.is_file():
        raise RuntimeError('Existing capture project/hotspot installation not found')
    if not STORAGE_MOUNT.is_mount() or not (STORAGE_MOUNT/'GO2-Capture/sessions').is_dir():
        raise RuntimeError('External capture disk must be mounted at /mnt/go2-capture')

    checked(['/usr/bin/python3','-m','py_compile',str(SOURCE/'recorder.py'),str(SOURCE/'recovery.py'),str(SOURCE/'hotspot_gateway.py')])
    checked(['/usr/bin/systemd-analyze','verify',str(SOURCE/'go2-capture-recovery.service')])
    checked(['/usr/bin/systemd-analyze','verify',str(SOURCE/'go2-preview-recorder.service')])
    checked(['/usr/sbin/visudo','-cf',str(SOURCE/'go2-capture-recovery.sudoers')])

    old_gateway_hash=hashlib.sha256(GATEWAY.read_bytes()).hexdigest()
    pin_config=json.loads(PIN_CONFIG.read_text(encoding='utf-8'))
    if pin_config.get('files',{}).get(str(GATEWAY))!=old_gateway_hash:
        raise RuntimeError('Existing gateway does not match its boot integrity pin')

    stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup=BACKUPS/stamp;backup.mkdir(parents=True,mode=0o700)
    copy_with_backup(SOURCE/'recorder.py',PROJECT/'recorder.py',backup)
    copy_with_backup(SOURCE/'recovery.py',PROGRAM/'recovery.py',backup)
    backup_existing(PIN_CONFIG,backup)
    copy_with_backup(SOURCE/'hotspot_gateway.py',GATEWAY,backup)
    copy_with_backup(SOURCE/'hotspot.html',PROJECT/'hotspot.html',backup)
    copy_with_backup(SOURCE/'hotspot.js',PROJECT/'hotspot.js',backup)
    copy_with_backup(SOURCE/'index.html',PROJECT/'index.html',backup)
    copy_with_backup(SOURCE/'ui.js',PROJECT/'ui.js',backup)
    copy_with_backup(SOURCE/'go2-capture-recovery.service',UNIT,backup)
    copy_with_backup(SOURCE/'go2-preview-recorder.service',RECORDER_UNIT,backup)
    copy_with_backup(SOURCE/'go2-capture-recovery.sudoers',SUDOERS,backup)
    (PROGRAM/'recovery.py').chmod(0o644);GATEWAY.chmod(0o644)
    UNIT.chmod(0o644);RECORDER_UNIT.chmod(0o644);SUDOERS.chmod(0o440)
    pin_config['files'][str(GATEWAY)]=hashlib.sha256(GATEWAY.read_bytes()).hexdigest()
    pin_temp=PIN_CONFIG.with_suffix('.go2-update-tmp')
    pin_temp.write_text(json.dumps(pin_config,indent=2)+'\n',encoding='utf-8')
    pin_temp.chmod(PIN_CONFIG.stat().st_mode & 0o777);os.replace(str(pin_temp),str(PIN_CONFIG))
    checked(['/usr/sbin/visudo','-cf',str(SUDOERS)])
    checked(['/usr/bin/systemd-analyze','verify',str(UNIT)])
    checked(['/usr/bin/systemctl','daemon-reload'])
    print('STAGED: recovery files installed; no service was restarted')
    print('BACKUP:',backup)
    print('NEXT: restart only the capture hotspot gateway in a maintenance window, then run the acceptance checklist')


if __name__=='__main__':
    main()
