import io,json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
import hotspot_gateway as G

class BoundaryTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  self.ready=Path(self.temp.name)/'ready';self.ready.write_text('{}')
  self.access=SimpleNamespace(config=dict(project=self.temp.name,ready_file=str(self.ready),network='192.168.50.0/24',public_origin='http://192.168.50.1',address='192.168.50.1'),backend=Mock(),low_battery=False,status=Mock(return_value={'ok':True}))
  self.access.backend.credential.return_value='local-test-secret'
  self.cls=G.handler(self.access)
 def request(self,path='/api/status',peer='192.168.50.10',method='GET',extra=None,body=b'{}'):
  h=object.__new__(self.cls);h.path=path;h.command=method;h.client_address=(peer,1234);h.headers={'Host':'192.168.50.1',**(extra or {})};h.rfile=io.BytesIO(body);h.wfile=io.BytesIO();h.json_reply=Mock();h.headers_for=Mock()
  with patch.object(Path,'stat',return_value=SimpleNamespace(st_uid=0,st_mode=0o100644)):
   h.proxy()
  return h
 def test_ap_status_without_browser_token(self):
  h=self.request();h.json_reply.assert_called_once_with(200,{'ok':True});self.access.backend.open.assert_not_called()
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
