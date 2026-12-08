import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from recorder import Recorder

class RecoveryTests(unittest.TestCase):
    def test_interrupted_data_preserved_and_never_resumed(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'20261118T120000-abcdef01';p.mkdir()
            manifest={'id':p.name,'state':'recording','recording_mode':'preview_only','task':{},'errors':0}
            (p/'manifest.json').write_text(json.dumps(manifest));(p/'segment-00000.bin').write_bytes(b'preserved')
            r=Recorder(tmp);r.recover_interrupted()
            self.assertEqual((p/'segment-00000.bin').read_bytes(),b'preserved')
            self.assertEqual(json.loads((p/'manifest.json').read_text())['state'],'interrupted')
            self.assertIsNone(r.session);self.assertIsNone(r.thread)
            self.assertFalse(json.loads((p/'quality.json').read_text())['session_ended_cleanly'])
            self.assertIsNone(json.loads((p/'quality.json').read_text())['integrity_ok'])
            self.assertEqual(r.snapshot()['startup_recovery'][0]['id'],p.name)

    def test_active_pointer_limits_recovery_to_one_external_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);active=root/'20261118T120000-abcdef01';active.mkdir()
            stale=root/'20261118T120001-abcdef02';stale.mkdir()
            for path in (active,stale):
                (path/'manifest.json').write_text(json.dumps({'id':path.name,'state':'recording'}))
            (root/'.active-session').write_text(active.name)
            r=Recorder(tmp);r.recover_interrupted()
            self.assertEqual(json.loads((active/'manifest.json').read_text())['state'],'interrupted')
            self.assertEqual(json.loads((stale/'manifest.json').read_text())['state'],'recording')
            self.assertFalse((root/'.active-session').exists())

    def test_orphan_communication_stopped_only_for_matching_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'20261118T120000-abcdef01';p.mkdir();(p/'manifest.json').write_text(json.dumps({'id':p.name,'state':'recording'}))
            r=Recorder(tmp,communication=True)
            with patch.object(r,'comm',return_value={'active':True,'session_id':'different'}) as call:
                with self.assertRaises(RuntimeError):r.recover_interrupted()
                self.assertEqual(call.call_count,1)
            self.assertEqual(json.loads((p/'manifest.json').read_text())['state'],'recording')

    def test_unavailable_history_does_not_block_startup_or_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);offline=root/'offline-storage';offline.mkdir()
            good=root/'20261118T120000-abcdef01';good.mkdir()
            (good/'manifest.json').write_text(json.dumps({'id':good.name,'state':'stopped',
                'started_monotonic_ns':1_000_000_000,'stopped_monotonic_ns':4_000_000_000}))
            r=Recorder(tmp);original=Path.is_dir
            def is_dir(path):
                if path.name=='offline-storage':raise PermissionError('storage removed')
                return original(path)
            with patch.object(Path,'is_dir',is_dir):
                r.recover_interrupted();snapshot=r.snapshot()
            self.assertEqual(snapshot['session_summaries'][0]['duration_seconds'],3.0)
            self.assertEqual(r.recovery[0]['id'],'offline-storage')
            self.assertEqual(r.recovery[0]['state'],'unavailable')

if __name__=='__main__':unittest.main()
