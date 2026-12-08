import io
import hashlib
import json
import struct
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
from unittest.mock import patch
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from recorder import Recorder, handler
from auth import Auth
from quality import assess_session

class Synthetic(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_GET(self):
        self.send_response(200)
        if self.path=='/video.mjpg':
            self.send_header('Content-Type','multipart/x-mixed-replace; boundary=frame');self.end_headers()
            try:
                for seq in range(1,80):
                    self.wfile.write(b'--frame\r\nX-Sequence: '+str(seq).encode()+b'\r\nContent-Length: 8\r\n\r\n\xff\xd8TEST\xff\xd9\r\n');self.wfile.flush();time.sleep(.02)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
        elif self.path.startswith('/api/points.bin'):
            self.send_header('X-Version',str(time.monotonic_ns()//100000000));self.send_header('X-Point-Count','1');self.end_headers();self.wfile.write(struct.pack('<fff',1,2,3))
        else:
            self.end_headers();self.wfile.write(json.dumps({'synthetic':True,'connected':True,'video':{'ready':True,'frames':time.monotonic_ns()//10000000},'lidar':{'point_count':1,'point_version':time.monotonic_ns()//100000000}}).encode())

class Integration(unittest.TestCase):
    def test_stale_cloud_is_skipped_and_session_is_bounded(self):
        class StaleSource(Recorder):
            counter=0
            def fetch(self,path):
                self.counter+=1
                if path.startswith('/api/points'):
                    return 200,{'X-Version':'638','X-Point-Count':'1'},struct.pack('<fff',1,2,3),0,1
                body=json.dumps({'connected':True,'video':{'ready':True,'frames':self.counter},'lidar':{'point_count':1,'point_version':638}}).encode()
                return 200,{},body,0,1
            def video(self):
                self.record('video',b'\xff\xd8TEST\xff\xd9',{'source_sequence':1});self.halt.wait(3)
        with tempfile.TemporaryDirectory() as tmp:
            recorder=StaleSource(tmp,minimum_free=0,max_seconds=1)
            task=recorder.tasks.create({'name':'stale source test'})
            with self.assertRaisesRegex(ValueError,'缓存点云'):recorder.start_task(task['id'])
            self.assertIsNone(recorder.session)
            # Internal runner still skips a cached baseline and honors an explicit test limit.
            recorder.start('bounded stale fixture',source_check={'point_version':638,'point_fresh_at_start':False});recorder.thread.join(3)
            state=recorder.snapshot()['session']
            self.assertEqual(state['state'],'stopped');self.assertEqual(state['points'],0)
            self.assertGreater(state['video'],0);self.assertFalse(state['source_check']['point_fresh_at_start'])
            self.assertEqual(state['stop_reason'],'session_duration_limit')
            self.assertIn('points',assess_session(Path(tmp)/state['id'])['missing_streams'])

    def test_capture_rotation_export_and_isolation(self):
        source=ThreadingHTTPServer(('127.0.0.1',0),Synthetic)
        threading.Thread(target=source.serve_forever,daemon=True).start()
        with tempfile.TemporaryDirectory() as tmp:
            r=Recorder(tmp,segment_seconds=.15,minimum_free=0)
            class Opener:
                def open(self,url,timeout):
                    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url.replace('127.0.0.1:18888','127.0.0.1:'+str(source.server_port)),timeout=timeout)
            r.opener=Opener(); sid=r.start('synthetic',{'task_id':'integration-task','site':'synthetic lab'})['id']
            with self.assertRaises(ValueError):r.start()
            time.sleep(.7);r.stop();state=r.snapshot()['session']
            self.assertEqual(state['state'],'stopped');self.assertGreater(state['video'],5,state)
            summary=next(item for item in r.snapshot()['session_summaries'] if item['id']==sid)
            self.assertGreater(summary['duration_seconds'],0.5)
            self.assertFalse(summary['duration_estimated'])
            self.assertGreater(state['points'],1);self.assertGreater(state['status'],0);self.assertGreater(state['segments'],1)
            path=Path(tmp)/sid;seen=0
            for index in path.glob('*.jsonl'):
                payload=index.with_suffix('.bin').read_bytes()
                for line in index.read_text().splitlines():
                    item=json.loads(line);body=payload[item['offset']:item['offset']+item['length']]
                    self.assertEqual(len(body),item['length']);self.assertIsNone(item['source_capture_timestamp'])
                    if item['kind']=='points':self.assertEqual(struct.unpack('<fff',body),(1,2,3))
                    elif item['kind']=='video':self.assertEqual(body,b'\xff\xd8TEST\xff\xd9')
                    seen+=1
            self.assertEqual(seen,state['video']+state['points']+state['status'])
            quality=assess_session(path)
            self.assertTrue(quality['integrity_ok']);self.assertEqual(quality['records'],seen)
            self.assertTrue(quality['payload_integrity_verified'])
            self.assertEqual(quality['missing_streams'],[]);self.assertIsNone(quality['synchronization_p95_ms'])
            self.assertFalse(quality['contract_requirements_met']);self.assertTrue(quality['session_ended_cleanly'])
            self.assertFalse(quality['clock_scope']['cross_boot_time_alignment_verified'])
            self.assertEqual(quality['task']['task_id'],'integration-task')
            self.assertFalse(json.loads((path/'manifest.json').read_text())['source_capabilities']['raw_imu'])
            from extract import extract
            self.assertEqual(extract(path,Path(tmp)/'extracted'),seen)
            auth=Auth(Path(tmp)/'access-token')
            web=ThreadingHTTPServer(('127.0.0.1',0),handler(r,auth));threading.Thread(target=web.serve_forever,daemon=True).start()
            base='http://127.0.0.1:'+str(web.server_port)
            http=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(CookieJar()))
            for route in ['/api/status','/export/'+sid,'/api/quality/'+sid]:
                with self.assertRaises(urllib.error.HTTPError) as caught:http.open(base+route)
                self.assertEqual(caught.exception.code,401)
            for route in ['/api/start','/api/stop']:
                request=urllib.request.Request(base+route,data=b'{}',headers={'Content-Type':'application/json'})
                with self.assertRaises(urllib.error.HTTPError) as caught:http.open(request)
                self.assertEqual(caught.exception.code,401)
            self.assertEqual(r.snapshot()['session']['state'],'stopped')
            request=urllib.request.Request(base+'/api/login',data=json.dumps({'token':auth.token}).encode(),headers={'Content-Type':'application/json'})
            with http.open(request) as response:
                cookie=response.headers['Set-Cookie'];self.assertIn('HttpOnly',cookie);self.assertIn('SameSite=Strict',cookie)
            with http.open(base+'/api/quality/'+sid) as response:self.assertTrue(json.load(response)['integrity_ok'])
            with http.open(base+'/export/'+sid) as response:
                with tarfile.open(fileobj=io.BytesIO(response.read())) as archive:
                    self.assertIn(sid+'/manifest.json',archive.getnames())
                    self.assertIn(sid+'/README.txt',archive.getnames())
                    self.assertIn(sid+'/extract.py',archive.getnames())
                    self.assertIn(sid+'/prepare_delivery.py',archive.getnames())
                    self.assertIn(sid+'/video_export.py',archive.getnames())
            def post(route,data):
                with http.open(urllib.request.Request(base+route,data=json.dumps(data).encode(),headers={'Content-Type':'application/json'})) as response:return json.load(response)
            task=post('/api/tasks',{'name':'室内采集','operator':'tester','site':'synthetic lab'})
            task_session=post('/api/tasks/'+task['id']+'/start',{})
            time.sleep(.35)
            with http.open(base+'/api/preview.jpg') as response:self.assertEqual(response.read(),b'\xff\xd8TEST\xff\xd9')
            post('/api/stop',{})
            from tasks import TaskStore
            self.assertIn(task_session['id'],TaskStore(Path(tmp)/'_tasks').get(task['id'])['session_ids'])
            with http.open(base+'/export/'+task_session['id']) as response:
                with tarfile.open(fileobj=io.BytesIO(response.read())) as archive:
                    extracted=Path(tmp)/'bundle';archive.extractall(extracted)
            bundle=extracted/task_session['id']
            import subprocess,sys
            subprocess.run([sys.executable,str(bundle/'extract.py'),str(bundle),str(bundle/'frames')],check=True,capture_output=True)
            ply=next((bundle/'frames').glob('*.ply')).read_bytes()
            self.assertIn(b'element vertex 1\n',ply);self.assertTrue(ply.endswith(struct.pack('<fff',1,2,3)))
            for route in ['/api/action','/api/move','/export/../../etc/passwd']:
                with self.assertRaises(urllib.error.HTTPError) as caught:http.open(base+route)
                self.assertEqual(caught.exception.code,404)
            request=urllib.request.Request(base+'/api/start',data=b'{}',headers={'Content-Type':'application/json','Origin':'http://foreign.invalid'})
            with self.assertRaises(urllib.error.HTTPError) as caught:http.open(request)
            self.assertEqual(caught.exception.code,403)
            with http.open(urllib.request.Request(base+'/api/logout',data=b'{}',headers={'Content-Type':'application/json'})):pass
            with self.assertRaises(urllib.error.HTTPError) as caught:http.open(base+'/api/status')
            self.assertEqual(caught.exception.code,401)
            web.shutdown();web.server_close()
        source.shutdown();source.server_close()

    def test_source_guard_and_low_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):Recorder(tmp,source='http://robot')
            with self.assertRaises(ValueError):Recorder(tmp,points_poll_hz=11)
            r=Recorder(tmp,minimum_free=10**30)
            with self.assertRaises(ValueError):r.start()
            with self.assertRaises(ValueError):r.start(task={'notes':'a'*1025})
            with self.assertRaises(ValueError):r.start(task={'unsupported':'x'})

    def test_external_storage_holds_payload_and_catalog_keeps_link(self):
        with tempfile.TemporaryDirectory() as catalog, tempfile.TemporaryDirectory() as storage:
            r=Recorder(catalog,storage=storage,minimum_free=0)
            with patch.object(Path,'symlink_to') as symlink:
                session=r.start('external fixture')
                r.stop()
            catalog_path=Path(catalog)/session['id']
            storage_path=Path(storage)/session['id']
            symlink.assert_called_once_with(storage_path,target_is_directory=True)
            self.assertTrue((storage_path/'manifest.json').is_file())
            status=r.snapshot()
            self.assertTrue(status['storage_external'])
            self.assertEqual(status['storage_path'],storage)

    def test_missing_external_storage_fails_closed(self):
        with tempfile.TemporaryDirectory() as catalog:
            missing=Path(catalog)/'not-mounted'
            with self.assertRaisesRegex(ValueError,'not mounted'):
                Recorder(catalog,storage=missing)

    def test_quality_detects_gaps_resets_and_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);rows=[]
            for i,seq in enumerate([1,3,0]):
                rows.append(dict(kind='points',offset=i,length=1,source_sequence=seq,received_monotonic_ns=i+1,
                    received_wall_ns=[10,12,11][i],
                    payload_sha256=hashlib.sha256(bytes([97+i])).hexdigest()))
            (path/'segment-00000.bin').write_bytes(b'abc')
            index=path/'segment-00000.jsonl';index.write_text('\n'.join(json.dumps(row) for row in rows))
            report=assess_session(path);self.assertTrue(report['integrity_ok'])
            self.assertEqual(report['streams']['points']['sequence_gaps'],1)
            self.assertEqual(report['streams']['points']['sequence_resets'],1)
            self.assertEqual(report['streams']['points']['wall_clock_regressions'],1)
            (path/'segment-00000.bin').write_bytes(b'xbc')
            self.assertFalse(assess_session(path)['integrity_ok'])
            (path/'segment-00000.bin').write_bytes(b'ab')
            self.assertFalse(assess_session(path)['integrity_ok'])

    def test_login_limit_and_session_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth=Auth(Path(tmp)/'token')
            for i in range(5):self.assertIsNone(auth.login('wrong','peer'))
            self.assertIsNone(auth.login(auth.token,'peer'))
            key=auth.login(auth.token,'other');self.assertTrue(auth.authorized('go2_recorder='+key))
            auth.sessions[key]=0;self.assertFalse(auth.authorized('go2_recorder='+key))

    def test_offline_wire_framing_without_sensor_claims(self):
        from wire_inspect import inspect_wire
        metadata=json.dumps({'topic':'rt/utlidar/voxel_map_compressed','data':{'timestamp':123}}).encode()
        payload=b'\x00\xff\x80exact-compressed-payload'
        normal=struct.pack('<HH',len(metadata),0)+metadata+payload
        extended=struct.pack('<HHII',2,0,len(metadata),0)+metadata+payload
        for wire in (normal,extended):
            result=inspect_wire(wire)
            self.assertEqual(wire[result['payload_offset']:],payload)
            self.assertEqual(result['payload_bytes'],len(payload))
            self.assertFalse(result['source_capture_timestamp_verified'])
            self.assertFalse(result['sensor_scan_completeness_verified'])
        for wire in (b'',b'\x02\0\0\0',normal[:10],struct.pack('<HH',65535,0)+b'a'):
            with self.assertRaises((ValueError,UnicodeDecodeError)):inspect_wire(wire)

if __name__=='__main__':unittest.main(verbosity=2)
