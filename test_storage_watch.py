import unittest

import storage_watch as S


class Result:
    def __init__(self, code=0, stdout=''):
        self.returncode=code;self.stdout=stdout


class StorageWatchTests(unittest.TestCase):
    def test_hotplug_recovers_storage_then_recorder(self):
        calls=[]
        def runner(command, timeout=40):
            calls.append(command)
            if command[1:4]==['is-active','--quiet',S.RECORDER]:return Result(3)
            if command[1:4]==['is-active','--quiet',S.STORAGE]:return Result(3)
            return Result()
        self.assertEqual(S.recover(runner),'recorder_started')
        self.assertIn(['/usr/bin/systemctl','start',S.STORAGE],calls)
        self.assertIn(['/usr/bin/systemctl','start',S.RECORDER],calls)

    def test_absent_disk_is_safe_noop(self):
        def runner(command, timeout=40):
            if command[1:4]==['is-active','--quiet',S.RECORDER]:return Result(3)
            if command[1:4]==['is-active','--quiet',S.STORAGE]:return Result(3)
            if command[1:3]==['start',S.STORAGE]:return Result(1)
            raise AssertionError(command)
        self.assertEqual(S.recover(runner),'storage_unavailable')

    def test_active_recorder_is_never_touched(self):
        calls=[]
        def runner(command, timeout=40):
            calls.append(command);return Result()
        self.assertEqual(S.recover(runner),'recorder_already_active')
        self.assertEqual(len(calls),1)


if __name__ == '__main__':
    unittest.main()
