"""The release archive is the same bytes on every Python the CI runs (3.8 and the newest): the hash below is fixed."""

import gzip
import hashlib
import io
import os
import tarfile
import tempfile
import unittest

from fakes import dist

ENTRIES = [
    ("bin/tool", b"#!/bin/sh\necho tool\n", 0o755),
    ("README.md", b"# a sample\n", 0o644),
    ("a/" + "b" * 60 + "/" + "c" * 60 + "/file.txt", b"x" * 600, 0o644),
]


class Reproducible(unittest.TestCase):
    def test_the_tar_bytes_are_fixed(self):
        raw = dist.tar_bytes("sample-1.0.0", ENTRIES)
        self.assertEqual(len(raw) % 10240, 0)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), GOLDEN)

    def test_tarfile_reads_it_back(self):
        with tempfile.TemporaryDirectory() as work:
            path = os.path.join(work, "sample.tar.gz")
            dist.tarball(path, "sample-1.0.0", ENTRIES)
            with open(path, "rb") as handle:
                self.assertEqual(gzip.decompress(handle.read()), dist.tar_bytes("sample-1.0.0", ENTRIES))
            with tarfile.open(path) as tar:
                members = tar.getmembers()
                self.assertEqual([m.name for m in members], ["sample-1.0.0/" + rel for rel, _, _ in sorted(ENTRIES)])
                for member, (_, data, mode) in zip(members, sorted(ENTRIES)):
                    self.assertTrue(member.isreg())
                    self.assertEqual((member.mode, member.uid, member.gid, member.mtime, member.uname), (mode, 0, 0, 0, "root"))
                    self.assertEqual(tar.extractfile(member).read(), data)

    def test_the_same_as_tarfile_on_python_3_8(self):
        """Python 3.8's tarfile (USTAR) wrote the same bytes: devmajor/devminor are zero fields, not empty."""
        header = dist.tar_bytes("sample-1.0.0", ENTRIES[:1])[:512]
        self.assertEqual(header[329:345], b"0000000\0" * 2)
        self.assertEqual(header[257:265], b"ustar\x0000")

    def test_a_path_too_long_is_refused(self):
        with self.assertRaises(SystemExit):
            dist.tar_bytes("sample-1.0.0", [("x" * 101 + "/" + "y" * 101, b"", 0o644)])


GOLDEN = "ca3f3bc0a65f9abdc6f18d0065052ad0972bfa0f919c45f9906801c941e9bf2d"


if __name__ == "__main__":
    unittest.main()
