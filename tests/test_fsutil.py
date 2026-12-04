import os
import stat
import tempfile
import unittest

import support  # noqa: F401
from backend import fsutil
from backend.store import Store


class SecureStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def mode(self, path):
        return stat.S_IMODE(os.lstat(path).st_mode)

    def test_creates_private_dir(self):
        d = fsutil.secure_dir(os.path.join(self.root, "state"))
        self.assertEqual(self.mode(d), 0o700)

    def test_tightens_loose_dir(self):
        d = os.path.join(self.root, "state")
        os.mkdir(d, 0o755)
        os.chmod(d, 0o755)
        fsutil.secure_dir(d)
        self.assertEqual(self.mode(d), 0o700)

    def test_refuses_symlinked_dir(self):
        real = os.path.join(self.root, "elsewhere")
        os.mkdir(real)
        link = os.path.join(self.root, "state")
        os.symlink(real, link)
        with self.assertRaises(fsutil.UnsafeState):
            fsutil.secure_dir(link)

    def test_refuses_file_as_dir(self):
        f = os.path.join(self.root, "state")
        open(f, "w").close()
        with self.assertRaises((fsutil.UnsafeState, FileExistsError)):
            fsutil.secure_dir(f)

    def test_file_created_private_and_tightened(self):
        p = os.path.join(self.root, "x.log")
        fsutil.touch_secure(p)
        self.assertEqual(self.mode(p), 0o600)
        os.chmod(p, 0o644)
        fsutil.touch_secure(p)
        self.assertEqual(self.mode(p), 0o600)

    def test_refuses_symlinked_file(self):
        target = os.path.join(self.root, "target")
        open(target, "w").close()
        link = os.path.join(self.root, "state.db")
        os.symlink(target, link)
        with self.assertRaises(fsutil.UnsafeState):
            fsutil.touch_secure(link)
        with self.assertRaises(fsutil.UnsafeState):
            Store(link)

    def test_refuses_dangling_symlink(self):
        link = os.path.join(self.root, "daemon.lock")
        os.symlink(os.path.join(self.root, "nowhere"), link)
        with self.assertRaises(fsutil.UnsafeState):
            fsutil.secure_file(link)
        self.assertFalse(os.path.exists(os.path.join(self.root, "nowhere")))
