import hashlib,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from recorder import Recorder
from quality import assess_session

class ReadinessTests(unittest.TestCase):
    def test_cached_points_cannot_pass_start_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=Recorder(tmp)
            samples=[{'connected':True,'video':{'ready':True,'frames':n},'lidar':{'point_version':7}} for n in (10,20)]
            with patch.object(r,'fetch',side_effect=[(200,{},json.dumps(s).encode(),0,1) for s in samples]),patch('recorder.time.sleep'):
                with self.assertRaisesRegex(ValueError,'缓存点云'):r.preflight_source()
            self.assertIsNone(r.session)

    def test_required_stream_stall_uses_progress_not_cached_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=Recorder(tmp);r.session={};r.comm_started=0;r.comm_progress={}
            value={'mirror':{'topics':{'rt/utlidar/voxel_map_compressed':5,'video_jpeg_with_media_time':20}}}
            r.communication_progress(value,1);r.communication_progress(value,10.9)
            with self.assertRaisesRegex(ValueError,'完整点云连续10秒'):r.communication_progress(value,11)
            self.assertEqual(r.session['stop_reason'],'required_stream_stalled')

    def test_communication_timing_is_delivery_gap_not_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'manifest.json').write_text(json.dumps({'state':'stopped','recording_mode':'communication_plus_preview'}))
            c=p/'communication';c.mkdir();rows=[];data=b'abcabc'
            for i,t in enumerate((1000000000,1250000000)):
                rows.append({'kind':'webrtc_message','topic':'rt/utlidar/voxel_map_compressed','offset':3*i,'length':3,'payload_sha256':hashlib.sha256(b'abc').hexdigest(),'received_monotonic_ns':t})
            (c/'segment-00000.bin').write_bytes(data);(c/'segment-00000.jsonl').write_text('\n'.join(json.dumps(r) for r in rows));(c/'capture.json').write_text('{}')
            q=assess_session(p);d=q['communication']['receipt_timing_by_topic']['rt/utlidar/voxel_map_compressed']
            self.assertEqual(d['max_receipt_gap_ms'],250)
            self.assertIsNone(q['synchronization_p95_ms'])
            self.assertIn('video_jpeg_with_media_time',q['communication']['required_streams_missing'])

if __name__=='__main__':unittest.main()
