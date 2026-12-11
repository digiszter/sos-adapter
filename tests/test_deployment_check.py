"""The deployment template's host check (examples/deployment/bin/check-hosts) against the fake GitHub: a host file passes
with its pinned CLI release and that CLI's own plan of every instance, and a wrong pin is red before any host sees it."""

import os
import shutil
import subprocess
import sys

from fakes import REPO, HostCase

CHECK = os.path.join(REPO, "examples", "deployment", "bin", "check-hosts")


class CheckHosts(HostCase):
    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, "deployment")
        os.makedirs(os.path.join(self.repo, "hosts"))
        self.good_cli = self.cli("0.2.1")
        self.good = self.adapter("1.0.0")

    def host(self, name, cli=None, instances=None, host=None):
        self.write(os.path.join(self.repo, "hosts", name + ".yaml"),
                   self.manifest_text(cli or self.good_cli, instances, host or name))

    def instance(self, release, **pin):
        return {"echo": dict({k: release[k] for k in ("repository", "version", "digest")}, **pin)}

    def check(self, expect, *files):
        # the repository's trust anchors: the copies of the release keys the test's releases are signed with
        trust = os.path.join(self.repo, "trust")
        shutil.rmtree(trust, ignore_errors=True)
        shutil.copytree(os.path.join(self.root, "etc", "sos-adapter", "trust"), trust)
        env = {k: v for k, v in os.environ.items() if not k.startswith("SOS_") and k != "GH_TOKEN"}
        env.update(SOS_API=self.github.url, PYTHONDONTWRITEBYTECODE="1")
        done = subprocess.run([sys.executable, CHECK] + list(files), cwd=self.repo, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=300)
        if done.returncode != expect:
            self.fail("check-hosts: exit %d, expected %d:\n%s" % (done.returncode, expect, done.stdout))
        return done.stdout

    def test_every_host_passes_with_its_own_pinned_cli_and_its_instances_planned(self):
        self.host("trial", instances=self.instance(self.good))
        self.host("lab", cli=self.cli("0.2.0"), instances={})
        out = self.check(0)
        self.assertIn("sos-adapter digiszter/sos-adapter 0.2.1", out)
        self.assertIn("sos-adapter digiszter/sos-adapter 0.2.0", out)
        self.assertIn("$ sos-adapter echo update plan", out)
        self.assertIn("digest verified, adapter.yaml valid", out)
        self.assertIn("2 host file(s), all passed", out)

    def test_releases_tagged_with_and_without_v_pass(self):
        # sos-adapter's releases up to 0.2.2 and an adapter's earlier ones are tagged vX.Y.Z, the later ones X.Y.Z.
        self.host("trial", cli=self.cli("0.2.2", v_tag=True), instances=self.instance(self.good))
        self.host("lab", instances=self.instance(self.adapter("0.9.0", tag="vtag", v_tag=True)))
        out = self.check(0)
        self.assertIn("sos-adapter digiszter/sos-adapter 0.2.2", out)
        self.assertIn("digest verified, adapter.yaml valid", out)
        self.assertIn("2 host file(s), all passed", out)
        self.assertIn("/releases/tags/v0.2.2", [p[-len("/releases/tags/v0.2.2"):] for p, _ in self.github.requests])

    def test_a_digest_of_another_version_is_red(self):
        other = self.adapter("1.0.1")
        self.host("trial", instances=self.instance(self.good, digest=other["digest"]))
        self.assertIn("do not belong together", self.check(1))

    def test_a_version_never_released_is_red(self):
        self.host("trial", instances=self.instance(dict(self.good, version="1.9.0")))
        self.assertIn("HTTP 404", self.check(1))

    def test_a_release_signed_with_another_key_is_red(self):
        foreign = self.adapter("1.0.0", tag="foreign", key=self.other_key)
        self.host("trial", instances=self.instance(foreign))
        self.assertIn("not signed by", self.check(1))

    def test_an_adapter_the_pinned_cli_does_not_accept_is_red(self):
        newer = self.adapter("1.1.0", tag="newcli", edit=lambda text: text.replace("min: 0.1.0", "min: 0.3.0"))
        self.host("trial", instances=self.instance(newer))
        self.assertIn("needs sos-adapter >= 0.3.0", self.check(1))

    def test_a_cli_pin_that_does_not_verify_is_red_before_any_command_runs(self):
        self.host("trial", cli=dict(self.good_cli, digest="sha256:" + "0" * 64), instances=self.instance(self.good))
        out = self.check(1)
        self.assertIn("does not hold the pinned package", out)
        self.assertNotIn("$ sos-adapter", out)

    def test_a_file_not_named_as_its_host_is_red_and_the_others_still_run(self):
        self.host("trial", instances=self.instance(self.good))
        self.host("renamed", instances={}, host="lab")
        out = self.check(1)
        self.assertIn("hosts/trial.yaml: passed", out)
        self.assertIn("the file of host lab is hosts/lab.yaml", out)
        self.assertIn("failed: hosts/renamed.yaml", out)

    def test_named_files_only(self):
        self.host("trial", instances=self.instance(self.good))
        self.host("broken", instances=self.instance(dict(self.good, version="1.9.0")))
        self.assertIn("1 host file(s), all passed", self.check(0, "hosts/trial.yaml"))
