"""The release archive is the same bytes on every Python the CI runs (3.8 and the newest): the hash below is fixed.
The version: a package carries the one the build stamped, a checkout runs as its newest release tag."""

import gzip
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

from fakes import CLI, dist, read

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


class Version(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sos-adapter-version-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(self, *args):
        subprocess.run(["git", "-C", self.tmp, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false"] + list(args), check=True, env=self.env, stdout=subprocess.DEVNULL)

    def version(self, text):
        with open(os.path.join(self.tmp, "sos-adapter"), "w") as handle:
            handle.write(text)
        out = subprocess.run([sys.executable, "-B", os.path.join(self.tmp, "sos-adapter"), "--version"], env=self.env,
                             stdout=subprocess.PIPE, universal_newlines=True, check=True).stdout
        return out.strip()

    def test_a_checkout_runs_as_its_newest_release_tag_and_accepts_what_that_release_accepts(self):
        script = read(CLI)
        self.assertEqual(self.version(script), "sos-adapter 0.0.0", "no repository")
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "feat: a")
        self.assertEqual(self.version(script), "sos-adapter 0.0.0", "no release tag (a shallow clone)")
        self.git("tag", "v0.2.1")
        self.git("commit", "-q", "--allow-empty", "-m", "fix: b")
        self.assertEqual(self.version(script), "sos-adapter 0.2.1", "a release tagged as the earlier ones, with v")
        self.git("tag", "0.2.2")
        self.git("commit", "-q", "--allow-empty", "-m", "fix: c")
        self.assertEqual(self.version(script), "sos-adapter 0.2.2", "a release tagged without v")
        module = dist.cli_module(os.path.join(self.tmp, "sos-adapter"))
        self.assertTrue(module.cli_compatible({"compatibility": {"cli": {"min": "0.2.2", "below": "1.0.0"}}}))
        self.assertFalse(module.cli_compatible({"compatibility": {"cli": {"min": "0.3.0", "below": "1.0.0"}}}))
        # The package's stamped version wins, also inside a repository with tags.
        self.assertEqual(self.version(dist.stamp(script, "0.3.0")), "sos-adapter 0.3.0")

    def test_a_shallow_clone_runs_as_the_newest_release_tag_before_its_commit_once_it_has_the_tags(self):
        origin = os.path.join(self.tmp, "origin")
        os.makedirs(origin)
        with open(os.path.join(origin, "sos-adapter"), "w") as handle:
            handle.write(read(CLI))
        for n, (subject, tag) in enumerate((("feat: a", "v0.2.0"), ("fix: b", "v0.2.1"), ("fix: c", "0.2.2"),
                                            ("fix: d", None))):
            env = dict(self.env, GIT_COMMITTER_DATE="2026-12-0%d 12:00:00 +0000" % (n + 1))
            run = ["git", "-C", origin, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                   "-c", "commit.gpgsign=false"]
            if n == 0:
                subprocess.run(run + ["init", "-q"], check=True, env=env)
            subprocess.run(run + ["add", "-A"], check=True, env=env)
            subprocess.run(run + ["commit", "-q", "--allow-empty", "-m", subject], check=True, env=env)
            if tag:
                subprocess.run(run + ["tag", tag], check=True, env=env)
        clone = os.path.join(self.tmp, "clone")
        subprocess.run(["git", "clone", "-q", "--depth", "1", "file://" + origin, clone], check=True, env=self.env,
                       stderr=subprocess.DEVNULL)
        script = os.path.join(clone, "sos-adapter")

        def version():
            return subprocess.run([sys.executable, "-B", script, "--version"], env=self.env, stdout=subprocess.PIPE,
                                  universal_newlines=True, check=True).stdout.strip()

        self.assertEqual(version(), "sos-adapter 0.0.0", "no tags in a shallow clone")
        subprocess.run(["git", "-C", clone, "fetch", "-q", "--tags"], check=True, env=self.env,
                       stderr=subprocess.DEVNULL)
        self.assertEqual(version(), "sos-adapter 0.2.2")
        module = dist.cli_module(script)
        self.assertTrue(module.cli_compatible({"compatibility": {"cli": {"min": "0.2.0", "below": "1.0.0"}}}))

    def test_the_build_stamps_one_version_line(self):
        self.assertIn('\nVERSION = "1.2.3"\n', dist.stamp(read(CLI), "1.2.3"))
        for bad in ("1.2", "v1.2.3", "1.2.3-rc1"):
            with self.assertRaises(SystemExit):
                dist.stamp(read(CLI), bad)
        with self.assertRaises(SystemExit):
            dist.stamp('VERSION = "0.0.0"\nVERSION = "0.0.0"\n', "1.2.3")


if __name__ == "__main__":
    unittest.main()
