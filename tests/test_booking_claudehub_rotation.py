import unittest
from scripts.rotate_booking_claudehub import replace_key
class TestRotation(unittest.TestCase):
    def test_only_key_changes(self):
        old=b"# comment\r\nX=one\r\nCLAUDEHUB_API_KEY=old-token-sample-123\r\nY=two\r\n"
        self.assertEqual(replace_key(old,b"new-token-sample-123"),old.replace(b"old-token-sample-123",b"new-token-sample-123"))
    def test_reject_duplicate_missing_and_unsafe(self):
        for raw in (b"X=a\n", b"CLAUDEHUB_API_KEY=x\nCLAUDEHUB_API_KEY=y\n"):
            with self.assertRaises(ValueError): replace_key(raw,b"new-token-sample-123")
        with self.assertRaises(ValueError): replace_key(b"CLAUDEHUB_API_KEY=x\n",b"new\nSECRET=x")
if __name__ == "__main__":
    unittest.main()
