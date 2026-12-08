import hashlib,json,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from auth import Auth
from pairing_qr import svg

class PairingTests(unittest.TestCase):
    def test_single_use_persistence_logout_and_no_plaintext_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'token';a=Auth(path);pair=a.pairing();key=a.pair(pair,'device')
            self.assertTrue(key);self.assertIsNone(a.pair(pair,'device'))
            cookie='go2_recorder='+key;self.assertTrue(a.authorized(cookie))
            stored=a.path.read_text();self.assertNotIn(key,stored);self.assertNotIn(pair,stored)
            b=Auth(path);self.assertTrue(b.authorized(cookie));b.logout(cookie)
            self.assertFalse(Auth(path).authorized(cookie))

    def test_expiry_replacement_and_clock_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=Auth(Path(tmp)/'token');old=a.pairing();new=a.pairing()
            self.assertIsNone(a.pair(old,'one'))
            a.pairings[hashlib.sha256(new.encode()).hexdigest()]=time.monotonic()-1
            self.assertIsNone(a.pair(new,'two'))
            key=a.pair(a.pairing(),'three');b=Auth(Path(tmp)/'token')
            with patch('auth.time.time',return_value=time.time()-120):self.assertFalse(b.authorized('go2_recorder='+key))

    def test_qr_has_quiet_zone_and_no_script(self):
        value='https://192.168.40.55:18890/#pair=one-time-example'
        image=svg(value);self.assertIn('viewBox=',image);self.assertIn('M4 4',image)
        self.assertNotIn('<script',image);self.assertNotIn('href',image)

if __name__=='__main__':unittest.main()
