import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import storage_manager as S


class Result:
    def __init__(self, returncode=0, stdout=''):
        self.returncode = returncode
        self.stdout = stdout


def topology(*usb_children):
    return {
        'blockdevices': [
            {'path': '/dev/nvme0n1', 'type': 'disk', 'size': 256 * 1024**3,
             'tran': 'nvme', 'children': [
                {'path': '/dev/nvme0n1p1', 'type': 'part', 'size': 250 * 1024**3,
                 'fstype': 'ext4', 'mountpoint': '/', 'tran': 'nvme'}]},
            {'path': '/dev/sdz', 'type': 'disk', 'size': 32 * 1024**2,
             'tran': 'usb', 'fstype': 'vfat'},
            *usb_children,
        ]}


class StorageManagerTests(unittest.TestCase):
    def test_selects_one_large_usb_filesystem_and_excludes_internal_and_wifi_media(self):
        disk = {'path': '/dev/sda', 'type': 'disk', 'size': 2 * 1024**4,
            'tran': 'usb', 'children': [{'path': '/dev/sda1', 'type': 'part',
            'size': 2 * 1024**4, 'fstype': 'exfat', 'mountpoint': None}]}
        items = S.eligible_devices(topology(disk)['blockdevices'])
        self.assertEqual([item['path'] for item in items], ['/dev/sda1'])

    def test_no_disk_has_clear_error_and_never_falls_back_to_internal_nvme(self):
        manager = S.StorageManager(runner=lambda command, timeout=15:
            Result(stdout=json.dumps(topology())))
        with self.assertRaisesRegex(S.StorageError, '未检测到外置'):
            manager.choose()

    def test_multiple_large_disks_are_rejected(self):
        disks = [
            {'path': '/dev/sda', 'type': 'disk', 'size': 1 * 1024**4,
             'tran': 'usb', 'fstype': 'exfat'},
            {'path': '/dev/sdb', 'type': 'disk', 'size': 2 * 1024**4,
             'tran': 'usb', 'fstype': 'ext4'},
        ]
        manager = S.StorageManager(runner=lambda command, timeout=15:
            Result(stdout=json.dumps(topology(*disks))))
        with self.assertRaisesRegex(S.StorageError, '多块'):
            manager.choose()

    def test_ensure_mounts_and_creates_data_directory_automatically(self):
        disk = {'path': '/dev/sda1', 'type': 'part', 'size': 2 * 1024**4,
            'tran': 'usb', 'fstype': 'exfat', 'mountpoint': None,
            'uuid': 'observed-only'}
        commands = []
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'capture'
            state = Path(tmp) / 'run/state.json'
            def runner(command, timeout=15):
                commands.append(command)
                if command[0].endswith('lsblk'):
                    return Result(stdout=json.dumps(topology(disk)))
                if command[0].endswith('mountpoint'):
                    return Result(returncode=1)
                if command[0].endswith('findmnt'):
                    return Result(returncode=1)
                return Result()
            manager = S.StorageManager(runner=runner, target=target, state=state)
            with patch.object(S.shutil, 'disk_usage', return_value=type('D', (),
                    {'free': 40960})()):
                value = manager.ensure()
            self.assertTrue((target / 'GO2-Capture/sessions').is_dir())
            self.assertEqual(value['selection'], 'dynamic_usb_mass_storage')
            self.assertIn(['/usr/bin/mount', '-t', 'exfat', '-o',
                'rw,nosuid,nodev,uid=1000,gid=1000,fmask=0022,dmask=0022',
                '/dev/sda1', str(target)], commands)
            self.assertEqual(json.loads(state.read_text())['uuid_observed'], 'observed-only')

    def test_parent_root_filesystem_is_not_treated_as_target_mount(self):
        calls=[]
        def runner(command, timeout=15):
            calls.append(command)
            if command[0].endswith('mountpoint'):
                return Result(returncode=1)
            if command[0].endswith('findmnt'):
                return Result(stdout='/dev/nvme0n1p1')
            return Result()
        manager=S.StorageManager(runner=runner, target='/mnt/go2-capture')
        self.assertIsNone(manager.current_source())
        self.assertFalse(any(command[0].endswith('findmnt') for command in calls))


if __name__ == '__main__':
    unittest.main()
