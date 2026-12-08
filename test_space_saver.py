import unittest

import install_jpeg_space_saver as S


class SpaceSaverTests(unittest.TestCase):
    def sample(self):
        return (S.CONSTANT_ANCHOR + '\n\ndef status():\n    return {\n        "video": {\n' +
            S.STATUS_ANCHOR + '        },\n    }\n\n' + S.OLD_READER + '\n')

    def test_exact_known_viewer_is_patched_and_compiles(self):
        value, changed = S.patched(self.sample())
        self.assertTrue(changed)
        self.assertIn('CAPTURE_VIDEO_WIDTH', value)
        self.assertIn('jpeg_space_saver_v1', value)
        self.assertIn('image.resize((CAPTURE_VIDEO_WIDTH, CAPTURE_VIDEO_HEIGHT)', value)
        self.assertIn('"profile": state.get("video_profile")', value)
        compile(value, 'app.py', 'exec')

    def test_install_is_idempotent(self):
        value, _ = S.patched(self.sample())
        again, changed = S.patched(value)
        self.assertFalse(changed)
        self.assertEqual(again, value)

    def test_unknown_viewer_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'reviewed version'):
            S.patched('different source')


if __name__ == '__main__':
    unittest.main()
