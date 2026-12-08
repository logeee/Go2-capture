import io,json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
import hotspot_gateway as G

class BoundaryTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  self.ready=Path(self.temp.name)/'ready';self.ready.write_text('{}')
  self.access=SimpleNamespace(config=dict(project=self.temp.name,ready_file=str(self.ready),network='192.168.50.0/24',public_origin='http://192.168.50.1',address='192.168.50.1'),backend=Mock(),low_battery=False,status=Mock(return_value={'ok':True}),recovery_status=Mock(return_value={'state':'running','step':'restarting_viewer'}),start_recovery=Mock(return_value={'state':'running','step':'requested'}))
  self.access.backend.credential.return_value='local-test-secret'
  self.cls=G.handler(self.access)
 def request(self,path='/api/status',peer='192.168.50.10',method='GET',extra=None,body=b'{}'):
  h=object.__new__(self.cls);h.path=path;h.command=method;h.client_address=(peer,1234);h.headers={'Host':'192.168.50.1',**(extra or {})};h.rfile=io.BytesIO(body);h.wfile=io.BytesIO();h.json_reply=Mock();h.headers_for=Mock()
  with patch.object(Path,'stat',return_value=SimpleNamespace(st_uid=0,st_mode=0o100644)):
   h.proxy()
  return h
 def test_ap_status_without_browser_token(self):
  h=self.request();h.json_reply.assert_called_once_with(200,{'ok':True});self.access.backend.open.assert_not_called()
 def test_recovery_status_survives_recorder_backend_failure(self):
  self.access.status.side_effect=OSError('recorder down')
  h=self.request('/api/recovery/status')
  h.json_reply.assert_called_once_with(200,{'state':'running','step':'restarting_viewer'})
  self.access.status.assert_not_called();self.access.backend.open.assert_not_called()
 def test_recovery_accepts_only_empty_fixed_request(self):
  headers={'Content-Type':'application/json','Content-Length':'2'}
  h=self.request('/api/recover',method='POST',extra=headers,body=b'{}')
  h.json_reply.assert_called_once_with(202,{'state':'running','step':'requested'})
  self.access.start_recovery.assert_called_once_with()
  self.access.start_recovery.reset_mock()
  body=b'{"service":"ssh.service"}'
  h=self.request('/api/recover',method='POST',extra={'Content-Type':'application/json','Content-Length':str(len(body))},body=body)
  self.assertEqual(h.json_reply.call_args.args[0],400)
  self.access.start_recovery.assert_not_called()
 def test_recovery_command_is_fixed_and_non_blocking(self):
  config=dict(project=self.temp.name,ready_file=str(self.ready),network='192.168.50.0/24',public_origin='http://192.168.50.1',address='192.168.50.1')
  access=G.CaptureAccess(config)
  access.recovery_status=Mock(return_value={'state':'idle'})
  with patch.object(G.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='')) as run:
   access.start_recovery()
  self.assertEqual(run.call_args.args[0],['/usr/bin/sudo','-n','/usr/bin/systemctl','start','--no-block','go2-capture-recovery.service'])
  self.assertNotIn('shell',run.call_args.kwargs)
 def test_healthy_pipeline_hides_stale_recovery_failure(self):
  config=dict(project=self.temp.name,ready_file=str(self.ready),network='192.168.50.0/24',public_origin='http://192.168.50.1',address='192.168.50.1')
  access=G.CaptureAccess(config);access.backend=Mock()
  access.backend.json.return_value={'session':None,'storage_external':True,
   'source_readiness':{'state':'ready'}}
  access.recovery_status=Mock(return_value={'state':'failed','step':'checking_storage',
   'message':'恢复失败：未检测到外置硬盘'})
  with patch.object(G,'reported_battery',return_value=None):state=access.status()
  self.assertEqual(state['recovery'],{'state':'idle','step':'healthy_after_previous_failure',
   'message':'系统已恢复正常'})
 def test_unhealthy_pipeline_keeps_recovery_failure_visible(self):
  config=dict(project=self.temp.name,ready_file=str(self.ready),network='192.168.50.0/24',public_origin='http://192.168.50.1',address='192.168.50.1')
  access=G.CaptureAccess(config);access.backend=Mock()
  access.backend.json.return_value={'session':None,'storage_external':True,
   'source_readiness':{'state':'points_not_advancing'}}
  failure={'state':'failed','step':'restarting_viewer','message':'恢复失败：点云未更新'}
  access.recovery_status=Mock(return_value=failure)
  with patch.object(G,'reported_battery',return_value=None):state=access.status()
  self.assertEqual(state['recovery'],failure)
 def test_sources_outside_ap_rejected(self):
  for peer in ('192.168.123.18','192.168.40.55','192.168.50.1','127.0.0.1'):
   self.assertEqual(self.request(peer=peer).json_reply.call_args.args[0],403)
 def test_loopback_requires_local_diagnostic_secret(self):
  self.assertEqual(self.request(peer='127.0.0.1',extra={'X-Go2-Local-Diagnostic':'local-test-secret'}).json_reply.call_args.args[0],200)
 def test_no_control_or_login_proxy(self):
  for path in ('/api/login','/api/pair','/api/move','/api/action','/api/control','/api/start','/api/stop','/api/status?next=http://evil','/api/tasks/../../control'):
   self.assertEqual(self.request(path).json_reply.call_args.args[0],404)
  self.access.backend.open.assert_not_called()
 def test_cross_origin_rejected(self):
  for extra in ({'Origin':'http://evil'},{'Sec-Fetch-Site':'cross-site'},{'Host':'evil'}):
   self.assertIn(self.request(extra=extra).json_reply.call_args.args[0],(400,403))
 def test_json_and_size_enforced(self):
  self.assertEqual(self.request('/api/stop',method='POST').json_reply.call_args.args[0],415)
  self.assertEqual(self.request('/api/stop',method='POST',extra={'Content-Type':'application/json','Content-Length':'8193'}).json_reply.call_args.args[0],413)
 def test_low_battery_blocks_new_recording(self):
  self.access.low_battery=True
  self.assertEqual(self.request('/api/start',method='POST',extra={'Content-Type':'application/json','Content-Length':'2'}).json_reply.call_args.args[0],409)
  self.access.backend.open.assert_not_called()

if __name__=='__main__':unittest.main()
