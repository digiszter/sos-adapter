"""The archive is never trusted: one top directory, regular files only, no way out, limits."""

import io
import os
import shutil
import tarfile
import tempfile
import unittest

from fakes import cli


def archive(path, members, top="pkg-1.0.0"):
    """members: (name, kind, data or link target); kind f (file), d (dir), l (symlink), h (hardlink), c (device)."""
    with tarfile.open(path, "w:gz") as tar:
        for name, kind, data in members:
            info = tarfile.TarInfo(name)
            if kind == "f":
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
                continue
            info.type = {"d": tarfile.DIRTYPE, "l": tarfile.SYMTYPE, "h": tarfile.LNKTYPE, "c": tarfile.CHRTYPE}[kind]
            if kind in "lh":
                info.linkname = data
            tar.addfile(info)
    return path


class Unpack(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sos-adapter-archive-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.outside = os.path.join(self.tmp, "outside")

    def unpack(self, members, allowed=None):
        path = archive(os.path.join(self.tmp, "pkg-1.0.0.tar.gz"), members)
        dest = os.path.join(self.tmp, "dest")
        if os.path.exists(dest):
            shutil.rmtree(dest)
        return cli.unpack(path, dest, "pkg-1.0.0", allowed)

    def test_a_good_archive(self):
        files = self.unpack([("pkg-1.0.0", "d", None), ("pkg-1.0.0/adapter.yaml", "f", b"x"),
                             ("pkg-1.0.0/bin/a", "f", b"y")])
        self.assertEqual(sorted(files), ["adapter.yaml", "bin/a"])
        self.assertEqual(os.stat(os.path.join(self.tmp, "dest", "bin", "a")).st_mode & 0o777, 0o644)

    def test_refused(self):
        cases = {
            "an absolute path": [("/etc/passwd", "f", b"x")],
            "a parent path": [("pkg-1.0.0/../outside", "f", b"x")],
            "a second top directory": [("other/a", "f", b"x")],
            "a symlink": [("pkg-1.0.0/a", "l", "/etc/passwd")],
            "a relative symlink": [("pkg-1.0.0/a", "l", "../../outside")],
            "a hardlink": [("pkg-1.0.0/a", "h", "/etc/passwd")],
            "a device": [("pkg-1.0.0/a", "c", None)],
            "a duplicate": [("pkg-1.0.0/a", "f", b"x"), ("pkg-1.0.0/a", "f", b"y")],
            "a duplicate through ./": [("pkg-1.0.0/a", "f", b"x"), ("pkg-1.0.0/./a", "f", b"y")],
            "a backslash": [("pkg-1.0.0/a\\b", "f", b"x")],
            "a file as the top": [("pkg-1.0.0", "f", b"x")],
            "a file then a directory": [("pkg-1.0.0/a", "f", b"x"), ("pkg-1.0.0/a/b", "f", b"y")],
        }
        for name, members in cases.items():
            with self.subTest(name):
                with self.assertRaises((cli.Refused, OSError)):
                    self.unpack(members)
                self.assertFalse(os.path.exists(self.outside))

    def test_an_unlisted_file(self):
        with self.assertRaisesRegex(cli.Refused, "not listed"):
            self.unpack([("pkg-1.0.0/a", "f", b"x"), ("pkg-1.0.0/b", "f", b"y")], allowed={"a"})

    def test_limits(self):
        saved = (cli.MAX_MEMBERS, cli.MAX_MEMBER, cli.MAX_UNPACKED)
        try:
            cli.MAX_MEMBERS = 3
            with self.assertRaisesRegex(cli.Refused, "more than 3 members"):
                self.unpack([("pkg-1.0.0/%d" % i, "f", b"x") for i in range(5)])
            cli.MAX_MEMBERS, cli.MAX_MEMBER = 2000, 10
            with self.assertRaisesRegex(cli.Refused, "larger than 10 bytes"):
                self.unpack([("pkg-1.0.0/a", "f", b"x" * 11)])
            cli.MAX_MEMBER, cli.MAX_UNPACKED = 100, 15
            with self.assertRaisesRegex(cli.Refused, "more than 15 bytes unpacked"):
                self.unpack([("pkg-1.0.0/a", "f", b"x" * 10), ("pkg-1.0.0/b", "f", b"x" * 10)])
        finally:
            cli.MAX_MEMBERS, cli.MAX_MEMBER, cli.MAX_UNPACKED = saved

    def test_not_an_archive(self):
        path = os.path.join(self.tmp, "pkg-1.0.0.tar.gz")
        with open(path, "wb") as handle:
            handle.write(b"not gzip at all")
        with self.assertRaisesRegex(cli.Refused, "not a gzip tar archive|a damaged archive"):
            cli.unpack(path, os.path.join(self.tmp, "dest"), "pkg-1.0.0")

    def test_a_truncated_archive(self):
        path = archive(os.path.join(self.tmp, "pkg-1.0.0.tar.gz"), [("pkg-1.0.0/a", "f", os.urandom(50000))])
        with open(path, "rb") as handle:
            data = handle.read()
        with open(path, "wb") as handle:
            handle.write(data[:len(data) // 2])
        with self.assertRaises(cli.Refused):
            cli.unpack(path, os.path.join(self.tmp, "dest"), "pkg-1.0.0")


class Sums(unittest.TestCase):
    def test_the_pinned_name(self):
        sums = b"%s  pkg-1.0.0.tar.gz\n%s  other.tar.gz\n" % (b"a" * 64, b"b" * 64)
        self.assertEqual(cli.pinned_name(sums, "sha256:" + "a" * 64, "r", "1.0.0"), "pkg-1.0.0.tar.gz")
        with self.assertRaisesRegex(cli.Refused, "do not belong together"):
            cli.pinned_name(sums, "sha256:" + "c" * 64, "r", "1.0.0")

    def test_malformed(self):
        for sums in (b"x  pkg.tar.gz\n", b"%s  ../pkg.tar.gz\n" % (b"a" * 64), b"%s  a/b.tar.gz\n" % (b"a" * 64)):
            with self.subTest(sums):
                with self.assertRaises(cli.Refused):
                    cli.pinned_name(sums, "sha256:" + "a" * 64, "r", "1.0.0")


class Units(unittest.TestCase):
    def test_root_and_privileges(self):
        ok = "[Service]\nDynamicUser=yes\nExecStart=/x\n"
        self.assertEqual(cli.unit_problems("a.service", ok), [])
        # Without a dynamic user, User= would name an existing account: refused (no script of the package makes one).
        self.assertNotEqual(cli.unit_problems("a.service", "[Service]\nUser=sos-x\nExecStart=/x\n"), [])
        self.assertEqual(cli.unit_problems("a.timer", "[Timer]\nOnCalendar=daily\n"), [])
        for text in ("[Service]\nExecStart=/x\n", "[Service]\nUser=root\nExecStart=/x\n",
                     "[Service]\nUser=0\nExecStart=/x\n", ok + "ExecStartPre=+/bin/sh\n", ok + "ExecStart=!/x\n",
                     ok + "ExecStopPost=-+/x\n", ok + "ExecStart=@!/x y\n", ok + "AmbientCapabilities=CAP_SYS_ADMIN\n",
                     ok + "PermissionsStartOnly=yes\n", "[Service]\nDynamicUser=no\nExecStart=/x\n"):
            with self.subTest(text):
                self.assertNotEqual(cli.unit_problems("a.service", text), [])


if __name__ == "__main__":
    unittest.main()
