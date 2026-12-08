import hashlib,json,tempfile,unittest
from pathlib import Path
from state_export import export_states

class StateExportTests(unittest.TestCase):
    def fixture(self,p,bad=False):
        folder=p/'communication';folder.mkdir();value={'type':'msg','topic':'rt/lf/sportmodestate','data':{'stamp':{'sec':123,'nanosec':987},'imu_state':{'accelerometer':[1.0,2.0,9.8],'gyroscope':[.1,.2,.3]}}};body=json.dumps(value).encode()
        (folder/'segment-00000.bin').write_bytes(body)
        row={'topic':value['topic'],'kind':'webrtc_message','framing':'json_text','offset':0,'length':len(body),'payload_sha256':('0'*64 if bad else hashlib.sha256(body).hexdigest()),'record_id':5,'received_monotonic_ns':456,'received_wall_ns':999}
        (folder/'segment-00000.jsonl').write_text(json.dumps(row)+'\n');return value,body
    def test_original_fields_and_clock_values_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);value,body=self.fixture(p);report,_=export_states(p);record=json.loads((p/'telemetry.jsonl').read_text())
            self.assertEqual(record['envelope'],value);self.assertEqual(record['received_monotonic_ns'],456);self.assertEqual(record['received_wall_ns_untrusted'],999)
            self.assertEqual((p/'communication/segment-00000.bin').read_bytes(),body);self.assertEqual(report['counts'][value['topic']],1)
            with self.assertRaises(ValueError):export_states(p)
    def test_corrupt_source_rejected_without_committing_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);_,body=self.fixture(p,bad=True)
            with self.assertRaisesRegex(ValueError,'payload mismatch'):export_states(p)
            self.assertFalse((p/'telemetry.jsonl').exists());self.assertEqual((p/'communication/segment-00000.bin').read_bytes(),body)

if __name__=='__main__':unittest.main()
