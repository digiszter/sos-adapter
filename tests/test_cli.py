"""The CLI's contract on a scratch host: the bootstrap and the self-update, an adapter's whole lifecycle, the refusals,
read-only check and plan, the lock, the controlled stop, the automatic rollback and the data that always stays."""

import fcntl
import hashlib
import io
import json
import os
import tarfile
import time
import unittest

from fakes import REPO, HostCase, read, tree

BROKEN = {"bin/sos-echo": read(os.path.join(REPO, "examples", "test-adapter", "bin", "sos-echo"))
          .replace("BROKEN = False", "BROKEN = True")}


def state_v2(text):
    return text.replace("  version: 1\n  reads: [1]", "  version: 2\n  reads: [1, 2]")


class Bootstrap(HostCase):
    def test_bootstrap_installs_the_pinned_cli(self):
        out = self.bootstrap().stdout
        self.assertIn("sos-adapter 0.1.0 is installed", out)
        self.assertEqual(self.sos("--version", expect=0).stdout.strip(), "sos-adapter 0.1.0")
        self.assertEqual(os.readlink(self.installed_cli), os.path.join(self.root, "opt", "sos-adapter", "cli", "current",
                                                                       "sos-adapter"))
        conf = read(os.path.join(self.root, "etc", "sos-adapter", "sos-adapter.conf"))
        self.assertIn("host=trial\n", conf)
        self.assertEqual(self.sos("list", expect=0).stdout.count("(no adapter instances)"), 1)

    def test_bootstrap_refuses_a_cli_release_of_another_signer(self):
        os.remove(os.path.join(self.root, "etc", "sos-adapter", "trust", "digiszter__sos-adapter.allowed_signers"))
        self.write(os.path.join(self.root, "etc", "sos-adapter", "trust", "digiszter__sos-adapter.allowed_signers"),
                   self.other_key.allowed("release@sos-adapter"))
        self.deployment()
        done = self.run_cli("self", "install", "--host", self.HOST, "--deployment", "/srv/deployment/hosts/trial.yaml",
                            "--api", self.github.url, expect=1)
        self.assertIn("not signed by release@sos-adapter", done.stdout)
        self.assertFalse(os.path.lexists(self.installed_cli))

    def test_offline_bootstrap(self):
        self.deployment()
        self.run_cli("self", "install", "--host", self.HOST, "--deployment", "/srv/deployment/hosts/trial.yaml",
                     "--from", self.pins["cli"]["dir"], expect=0)
        self.assertEqual(self.sos("--version", expect=0).stdout.strip(), "sos-adapter 0.1.0")

    def test_self_update_check_plan_apply_rollback(self):
        self.bootstrap()
        self.pins["cli"] = self.cli("0.1.1")
        self.deployment()
        self.assertIn("an update is pending", self.unchanged(lambda: self.sos("self", "update", "check", expect=3)).stdout)
        self.assertIn("0.1.0 -> 0.1.1", self.unchanged(lambda: self.sos("self", "update", "plan", expect=0)).stdout)
        self.sos("self", "update", "apply", expect=0)
        self.assertEqual(self.sos("--version", expect=0).stdout.strip(), "sos-adapter 0.1.1")
        status = json.loads(self.sos("self", "status", "--json", expect=0).stdout)
        self.assertEqual((status["installed"], status["previous"], status["releases"]), ("0.1.1", "0.1.0", ["0.1.0", "0.1.1"]))
        self.sos("self", "update", "check", expect=0)
        self.sos("self", "rollback", expect=0)
        self.assertEqual(self.sos("--version", expect=0).stdout.strip(), "sos-adapter 0.1.0")

    def test_self_update_to_a_release_tagged_as_the_earlier_ones_with_v(self):
        self.bootstrap()
        self.pins["cli"] = self.cli("0.1.3", v_tag=True)
        self.deployment()
        self.assertIn("0.1.0 -> 0.1.3", self.unchanged(lambda: self.sos("self", "update", "plan", expect=0)).stdout)
        self.sos("self", "update", "apply", expect=0)
        self.assertEqual(self.sos("--version", expect=0).stdout.strip(), "sos-adapter 0.1.3")

    def test_self_update_refuses_a_digest_that_is_not_the_release(self):
        self.bootstrap()
        bad = dict(self.cli("0.1.1"), digest=self.cli("0.1.0")["digest"])
        self.deployment(cli=bad)
        done = self.unchanged(lambda: self.sos("self", "update", "apply", expect=1))
        self.assertIn("do not belong together", done.stdout)


class Lifecycle(HostCase):
    def setUp(self):
        super().setUp()
        self.bootstrap()

    def install_running(self, release):
        self.pin(release)
        self.sos(self.INSTANCE, "install", expect=0)
        self.fill_env()
        self.sos(self.INSTANCE, "install", expect=0)
        self.assertEqual(self.current(), release["version"])

    def test_install_update_rollback_uninstall(self):
        self.pin(self.adapter("0.1.0"))
        out = self.sos(self.INSTANCE, "install", expect=0).stdout
        self.assertIn("fill it in, then: sos-adapter echo install", out)
        env = self.env_path()
        self.assertEqual(os.stat(env).st_mode & 0o777, 0o600)
        self.assertEqual(self.systemd().get(self.unit("serve.service"), {}).get("enabled", False), False)
        self.assertEqual(self.sos(self.INSTANCE, "validate", expect=1).stdout.count("SOS_TOKEN is empty"), 1)
        self.fill_env()
        self.sos(self.INSTANCE, "install", expect=0)
        units = self.systemd()
        self.assertTrue(units[self.unit("serve.service")]["enabled"])
        self.assertEqual(units[self.unit("serve.service")]["active"], "active")
        self.assertEqual(units[self.unit("run.timer")]["active"], "active")
        self.assertNotIn(self.unit("run.service"), [u for u, s in units.items() if s.get("enabled")])
        rendered = read(os.path.join(self.root, "etc", "systemd", "system", self.unit("run.service")))
        self.assertIn("ExecStart=/opt/sos-adapter/adapters/echo/current/bin/sos-echo --run", rendered)
        self.assertIn("EnvironmentFile=/etc/sos-adapter/instances/echo/env", rendered)
        self.assertIn("StateDirectory=sos-adapter-echo", rendered)
        self.assertIn("Environment=SOS_BINDING=test.echo/trial", rendered)
        self.assertNotIn("@", rendered.replace("@INSTANCE", ""))
        self.sos(self.INSTANCE, "validate", expect=0)
        self.assertIn("-u sos-echo_run.service", self.sos(self.INSTANCE, "logs", "-n", "5", expect=0).stdout)
        status = json.loads(self.sos(self.INSTANCE, "status", "--json", expect=0).stdout)
        self.assertEqual((status["installed"], status["state_version"], status["config"]["mode"]), ("0.1.0", 1, "600"))
        listing = json.loads(self.sos("list", "--json", expect=0).stdout)
        self.assertEqual(listing["instances"][0]["state"], "up to date")

        # The operator's data: the settings and the spool of the state directory.
        spool = os.path.join(self.root, "var", "lib", "sos-adapter-echo", "spool", "runs.log")
        self.write(spool, "a collected run\n")
        kept = {p: read(p) for p in (env, spool)}
        # The operator switched the timer off: an update keeps it off.
        self.set_unit(self.unit("run.timer"), enabled=False, active="inactive")

        self.pin(self.adapter("0.2.0"))
        self.unchanged(lambda: self.sos(self.INSTANCE, "update", "check", expect=3))
        plan = self.unchanged(lambda: self.sos(self.INSTANCE, "update", "plan", expect=0)).stdout
        self.assertIn("0.1.0 -> 0.2.0", plan)
        self.assertIn("rollback:  to 0.1.0 possible", plan)
        self.unchanged(lambda: self.sos(self.INSTANCE, "update", "plan", "--json", expect=0))
        self.sos(self.INSTANCE, "update", "apply", expect=0)
        self.assertEqual(self.current(), "0.2.0")
        units = self.systemd()
        self.assertEqual(units[self.unit("serve.service")]["active"], "active")
        self.assertFalse(units[self.unit("run.timer")]["enabled"])
        self.assertEqual(units[self.unit("run.timer")]["active"], "inactive")
        self.sos(self.INSTANCE, "update", "check", expect=0)
        self.assertIn("nothing to do", self.sos(self.INSTANCE, "update", "plan", expect=0).stdout)

        self.sos(self.INSTANCE, "rollback", expect=0)
        self.assertEqual(self.current(), "0.1.0")
        self.assertEqual(self.systemd()[self.unit("serve.service")]["active"], "active")
        self.assertIn("differs from the pin", self.sos("list", expect=0).stdout)
        self.sos(self.INSTANCE, "update", "apply", expect=0)
        self.assertEqual(self.current(), "0.2.0")

        self.sos(self.INSTANCE, "uninstall", expect=0)
        self.assertFalse(os.path.exists(os.path.join(self.root, "opt", "sos-adapter", "adapters", "echo")))
        self.assertEqual([u for u in os.listdir(os.path.join(self.root, "etc", "systemd", "system"))], [])
        self.assertEqual({p: read(p) for p in kept}, kept)
        self.assertTrue(os.path.exists(os.path.join(self.root, "var", "lib", "sos-adapter", "instances", "echo.json")))
        # Installed again, it takes the kept settings over and runs at once.
        self.sos(self.INSTANCE, "install", expect=0)
        self.assertEqual(self.systemd()[self.unit("serve.service")]["active"], "active")
        self.assertEqual({p: read(p) for p in kept}, kept)

    def test_a_failed_update_rolls_back_and_keeps_the_data(self):
        self.install_running(self.adapter("0.1.0"))
        env = read(self.env_path())
        # A release from another repository is the same adapter type: the update goes ahead, and fails.
        self.pin(self.adapter("0.2.0", tag="broken", files=BROKEN))
        done = self.sos(self.INSTANCE, "update", "apply", expect=1)
        self.assertIn("the switch to 0.2.0 failed", done.stdout)
        self.assertIn("rolled back to 0.1.0: it runs as before the update", done.stdout)
        self.assertEqual(self.current(), "0.1.0")
        self.assertIsNone(json.loads(self.sos(self.INSTANCE, "status", "--json").stdout)["previous"])
        self.assertEqual(self.systemd()[self.unit("serve.service")]["active"], "active")
        self.assertTrue(self.systemd()[self.unit("run.timer")]["enabled"])
        self.assertEqual(read(self.env_path()), env)
        status = json.loads(self.sos(self.INSTANCE, "status", "--json", expect=0).stdout)
        self.assertIsNone(status["operation"])
        self.assertEqual(status["state_version"], 1)

    def test_no_automatic_rollback_when_the_old_version_cannot_read_the_new_state(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0", tag="broken2", files=BROKEN, edit=state_v2))
        done = self.sos(self.INSTANCE, "update", "apply", expect=1)
        self.assertIn("no automatic rollback; the units are stopped", done.stdout)
        self.assertEqual(self.current(), "0.2.0")
        self.assertEqual(self.systemd()[self.unit("serve.service")]["active"], "inactive")
        self.assertIn("an interrupted operation", self.sos(self.INSTANCE, "status", expect=0).stdout)

    def test_a_failed_switch_bars_a_rollback_to_a_version_that_cannot_read_its_state(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0", tag="broken2", files=BROKEN, edit=state_v2))
        self.sos(self.INSTANCE, "update", "apply", expect=1)
        status = json.loads(self.sos(self.INSTANCE, "status", "--json").stdout)
        self.assertEqual((status["state_version"], status["state_formats"]), (1, [1, 2]))
        # 0.2.0 started and may have written format 2: 0.1.0 (reads 1) is not started again.
        done = self.unchanged(lambda: self.sos(self.INSTANCE, "rollback", expect=1))
        self.assertIn("the installed state may be in format 2", done.stdout)
        self.assertIn("rollback 0.1.0 --state-format N", done.stdout)
        self.unchanged(lambda: self.sos(self.INSTANCE, "rollback", "0.1.0", "--state-format", "2", expect=1))
        self.unchanged(lambda: self.sos(self.INSTANCE, "rollback", "0.1.0", "--state-format", "x", expect=1))
        # The operator restored the state by hand and says so.
        done = self.sos(self.INSTANCE, "rollback", "0.1.0", "--state-format", "1", expect=0)
        self.assertIn("the state is in format 1", done.stdout)
        self.assertEqual(self.current(), "0.1.0")
        self.assertEqual(self.systemd()[self.unit("serve.service")]["active"], "active")
        status = json.loads(self.sos(self.INSTANCE, "status", "--json").stdout)
        self.assertEqual((status["state_version"], status["state_formats"], status["operation"]), (1, [1], None))

    def test_a_declared_state_format_is_kept_only_when_the_rollback_goes_ahead(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0", tag="broken2", files=BROKEN, edit=state_v2))
        self.sos(self.INSTANCE, "update", "apply", expect=1)
        # Someone started the failed version's timer by hand, and it does not stop.
        self.set_unit(self.unit("run.timer"), stuck=True, active="active")
        before = tree(self.root)
        self.sos(self.INSTANCE, "rollback", "0.1.0", "--state-format", "1", expect=1)
        self.assertEqual(tree(self.root), before)
        status = json.loads(self.sos(self.INSTANCE, "status", "--json").stdout)
        self.assertEqual((status["state_formats"], status["operation"]["to"]), ([1, 2], "0.2.0"))

    def test_a_fixed_release_after_a_failed_switch_must_read_its_state(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0", tag="broken2", files=BROKEN, edit=state_v2))
        self.sos(self.INSTANCE, "update", "apply", expect=1)
        # A fix that reads format 1 only would lose what 0.2.0 may have written.
        self.pin(self.adapter("0.2.1", tag="reads1"))
        done = self.unchanged(lambda: self.sos(self.INSTANCE, "update", "plan", expect=1))
        self.assertIn("may be in format 2", done.stdout)
        self.pin(self.adapter("0.2.2", tag="reads12", edit=state_v2))
        self.sos(self.INSTANCE, "update", "apply", expect=0)
        self.assertEqual(self.systemd()[self.unit("serve.service")]["active"], "active")
        status = json.loads(self.sos(self.INSTANCE, "status", "--json").stdout)
        self.assertEqual((status["state_formats"], status["operation"]), ([2], None))

    def test_state_formats_bound_updates_and_rollbacks(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0", tag="state2", edit=state_v2))
        self.sos(self.INSTANCE, "update", "apply", expect=0)
        self.assertEqual(json.loads(self.sos(self.INSTANCE, "status", "--json").stdout)["state_version"], 2)
        # 0.1.0 reads format 1 only: no rollback to it.
        done = self.unchanged(lambda: self.sos(self.INSTANCE, "rollback", expect=1))
        self.assertIn("a rollback would lose it", done.stdout)
        # A release that reads format 1 only is refused before anything changes.
        self.pin(self.adapter("0.3.0", tag="state2"))
        done = self.unchanged(lambda: self.sos(self.INSTANCE, "update", "plan", expect=1))
        self.assertIn("an update would lose it", done.stdout)
        self.unchanged(lambda: self.sos(self.INSTANCE, "update", "apply", expect=1))

    def test_a_failing_self_check_changes_nothing(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0", tag="nocheck", edit=lambda t: t.replace("expect: sos-echo", "expect: other")))
        done = self.unchanged(lambda: self.sos(self.INSTANCE, "update", "apply", expect=1))
        self.assertIn("the self-check failed", done.stdout)
        self.unchanged(lambda: self.sos(self.INSTANCE, "update", "plan", expect=1))

    def test_a_running_collection_ends_before_the_switch(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0"))
        self.set_unit(self.unit("run.service"), active="activating", until=time.time() + 1.5)
        started = time.monotonic()
        done = self.sos(self.INSTANCE, "update", "apply", expect=0)
        self.assertGreaterEqual(time.monotonic() - started, 1.0)
        self.assertIn("waiting for the running sos-echo_run.service to end", done.stdout)
        calls = [" ".join(c) for c in self.calls()]
        timer, service = calls.index("stop sos-echo_run.timer"), calls.index("stop sos-echo_run.service")
        self.assertLess(timer, service)
        self.assertEqual(self.current(), "0.2.0")

    def test_a_unit_that_does_not_stop_refuses_the_update(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0"))
        self.set_unit(self.unit("serve.service"), stuck=True)
        done = self.sos(self.INSTANCE, "update", "apply", expect=1)
        self.assertIn("sos-echo_serve.service is active after systemctl stop (exit 1", done.stdout)
        self.assertIn("nothing was switched, the units run as before", done.stdout)
        self.assertEqual(self.current(), "0.1.0")
        units = self.systemd()
        self.assertEqual(units[self.unit("run.timer")]["active"], "active")
        self.assertEqual(units[self.unit("serve.service")]["active"], "active")
        status = json.loads(self.sos(self.INSTANCE, "status", "--json").stdout)
        self.assertEqual((status["installed"], status["operation"], status["state_formats"]), ("0.1.0", None, [1]))

    def test_a_timer_that_does_not_stop_refuses_the_update(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0"))
        self.set_unit(self.unit("run.timer"), stuck=True)
        done = self.sos(self.INSTANCE, "update", "apply", expect=1)
        self.assertIn("sos-echo_run.timer is active after systemctl stop", done.stdout)
        self.assertEqual(self.current(), "0.1.0")
        # The timer did not stop: the services were not even touched.
        self.assertNotIn(["stop", self.unit("serve.service")], self.calls())

    def test_a_unit_that_does_not_stop_refuses_the_rollback_and_the_uninstall(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0"))
        self.sos(self.INSTANCE, "update", "apply", expect=0)
        self.set_unit(self.unit("serve.service"), stuck=True)
        before = tree(self.root)
        done = self.sos(self.INSTANCE, "rollback", expect=1)
        self.assertIn("nothing was rolled back", done.stdout)
        self.assertEqual(tree(self.root), before)
        done = self.sos(self.INSTANCE, "uninstall", expect=1)
        self.assertIn("nothing was removed", done.stdout)
        self.assertEqual(tree(self.root), before)
        self.assertTrue(os.path.exists(os.path.join(self.root, "etc", "systemd", "system", self.unit("serve.service"))))
        self.assertEqual(self.systemd()[self.unit("run.timer")]["active"], "active")

    def test_a_failed_version_that_does_not_stop_is_not_rolled_back(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0", tag="broken", files=BROKEN))
        # The timer stops for the switch, then no more.
        self.set_unit(self.unit("run.timer"), stuck=True, stop_ok=1)
        done = self.sos(self.INSTANCE, "update", "apply", expect=1)
        self.assertIn("0.2.0 could not be stopped", done.stdout)
        self.assertIn("no rollback", done.stdout)
        self.assertEqual(self.current(), "0.2.0")
        status = json.loads(self.sos(self.INSTANCE, "status", "--json").stdout)
        self.assertIsNotNone(status["operation"])

    def test_a_stop_that_exits_nonzero_but_stops_goes_ahead(self):
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0"))
        # A systemctl whose stop stops the unit and still exits 1.
        wrapper = os.path.join(self.tmp, "systemctl-exit1")
        self.write(wrapper, "#!/bin/sh\n'%s' \"$@\"\ncode=$?\n[ \"$1\" = stop ] && exit 1\nexit $code\n"
                   % self.env["SOS_ADAPTER_SYSTEMCTL"], 0o755)
        self.env["SOS_ADAPTER_SYSTEMCTL"] = wrapper
        done = self.sos(self.INSTANCE, "update", "apply", expect=0)
        self.assertIn("note: systemctl stop sos-echo_serve.service: exit 1, but it is inactive", done.stdout)
        self.assertEqual(self.current(), "0.2.0")

    def test_one_operation_at_a_time(self):
        self.pin(self.adapter("0.1.0"))
        lock = os.path.join(self.root, "var", "lib", "sos-adapter", "lock")
        with open(lock, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            done = self.unchanged(lambda: self.sos(self.INSTANCE, "install", expect=1))
        self.assertIn("another sos-adapter operation is running", done.stdout)

    def test_the_adapter_never_touches_the_cli(self):
        cli = tree(os.path.join(self.root, "opt", "sos-adapter", "cli"))
        sbin = os.readlink(self.installed_cli)
        self.install_running(self.adapter("0.1.0"))
        self.pin(self.adapter("0.2.0"))
        self.sos(self.INSTANCE, "update", "apply", expect=0)
        self.sos(self.INSTANCE, "uninstall", expect=0)
        self.assertEqual(tree(os.path.join(self.root, "opt", "sos-adapter", "cli")), cli)
        self.assertEqual(os.readlink(self.installed_cli), sbin)

    def test_offline_install(self):
        release = self.adapter("0.1.0")
        self.pin(release)
        self.fill_env()
        self.sos(self.INSTANCE, "install", "--from", release["dir"], expect=0)
        self.assertEqual(self.current(), "0.1.0")

    def test_releases_tagged_with_and_without_v_install_and_update(self):
        # The earlier releases are tagged vX.Y.Z, the later ones X.Y.Z: the tag X.Y.Z is asked for first.
        old = self.adapter("0.1.0", tag="vtag", v_tag=True)
        self.github.requests.clear()
        self.install_running(old)
        tags = [p.rsplit("/", 1)[1] for p, _ in self.github.requests if "/releases/tags/" in p]
        self.assertEqual(tags[:2], ["0.1.0", "v0.1.0"])
        new = self.adapter("0.2.0", tag="vtag")
        self.pin(new)
        self.github.requests.clear()
        self.assertIn("0.1.0 -> 0.2.0", self.unchanged(lambda: self.sos(self.INSTANCE, "update", "plan", expect=0)).stdout)
        self.assertEqual({p.rsplit("/", 1)[1] for p, _ in self.github.requests if "/releases/tags/" in p}, {"0.2.0"})
        self.sos(self.INSTANCE, "update", "apply", expect=0)
        self.assertEqual(self.current(), "0.2.0")
        self.sos(self.INSTANCE, "rollback", expect=0)
        self.assertEqual(self.current(), "0.1.0")

    def test_the_token_is_not_sent_to_a_redirect(self):
        self.write(os.path.join(self.root, "etc", "sos-adapter", "github-token"), "test-token\n", 0o600)
        self.pin(self.adapter("0.1.0"))
        self.github.requests.clear()
        self.sos(self.INSTANCE, "install", expect=0)
        api = [a for p, a in self.github.requests if p.startswith("/repos/")]
        files = [a for p, a in self.github.requests if p.startswith("/download/")]
        self.assertTrue(api and files)
        self.assertEqual(set(api), {"Bearer test-token"})
        self.assertEqual(set(files), {None})

    def test_a_token_file_must_be_private(self):
        self.write(os.path.join(self.root, "etc", "sos-adapter", "github-token"), "test-token\n", 0o644)
        self.pin(self.adapter("0.1.0"))
        self.assertIn("its mode must be 600", self.unchanged(lambda: self.sos(self.INSTANCE, "install", expect=1)).stdout)

    def test_an_instance_removed_from_the_manifest_is_listed(self):
        self.install_running(self.adapter("0.1.0"))
        self.pins["instances"] = {}
        self.deployment()
        self.assertIn("not in the manifest (sos-adapter echo uninstall)", self.sos("list", expect=0).stdout)
        self.sos(self.INSTANCE, "uninstall", expect=0)


class Refusals(HostCase):
    """Every refusal leaves the host as it was."""

    def setUp(self):
        super().setUp()
        self.bootstrap()
        self.good = self.adapter("0.1.0")

    def refused(self, pin, message, command=("install",), **extra):
        self.pins["instances"][self.INSTANCE] = dict({k: pin[k] for k in ("repository", "version", "digest")}, **extra)
        self.deployment()
        done = self.unchanged(lambda: self.sos(self.INSTANCE, *command, expect=1))
        self.assertIn(message, done.stdout)
        if command == ("install",):
            self.unchanged(lambda: self.sos(self.INSTANCE, "update", "plan", expect=1))

    def test_a_digest_of_another_package(self):
        other = self.adapter("0.2.0")
        self.refused(dict(self.good, digest=other["digest"]), "do not belong together")

    def test_github_reports_another_digest(self):
        release = self.adapter("0.1.0", tag="ghdigest", digests={"sos-test-echo-0.1.0.tar.gz": "sha256:" + "0" * 64})
        self.refused(release, "GitHub's digest")

    def test_a_tampered_archive(self):
        release = self.adapter("0.1.0", tag="tampered")
        archive = os.path.join(release["dir"], "sos-test-echo-0.1.0.tar.gz")
        with open(archive, "ab") as handle:
            handle.write(b"\0")
        self.refused(release, "its sha256 is not the pinned")

    def test_another_signer(self):
        self.refused(self.adapter("0.1.0", tag="signer", key=self.other_key), "not signed by release@sos-test-echo-signer")

    def test_a_signer_that_the_anchor_does_not_name(self):
        self.refused(self.good, "not signed by release@other", signer="release@other")

    def test_no_trust_anchor(self):
        os.remove(os.path.join(self.root, "etc", "sos-adapter", "trust", "digiszter__sos-test-echo.allowed_signers"))
        self.refused(self.good, "no trust anchor for digiszter/sos-test-echo")

    def test_a_draft_release(self):
        self.refused(self.adapter("0.1.0", tag="draft", draft=True), "is a draft")

    def test_a_missing_release(self):
        self.refused(dict(self.good, version="9.9.9"), "not found, or the download token cannot read it")

    def test_an_unknown_package_manifest_version(self):
        release = self.adapter("0.1.0", tag="v2", edit=lambda t: t.replace("sos-adapter/adapter/v1", "sos-adapter/adapter/v2"))
        self.refused(release, "manifest version sos-adapter/adapter/v2 is not supported by sos-adapter 0.1.0")

    def test_an_unknown_package_manifest(self):
        release = self.adapter("0.1.0", tag="unknown", edit=lambda t: t.replace("sos-adapter/adapter/v1", "something/else"))
        self.refused(release, 'schema "something/else" is unknown')

    def test_no_package_manifest(self):
        release = self.adapter("0.1.0", tag="nomanifest")
        # A package without adapter.yaml: rebuilt by hand from the good one.
        archive = os.path.join(release["dir"], "sos-test-echo-0.1.0.tar.gz")
        with tarfile.open(archive) as tar:
            members = [(m, tar.extractfile(m).read()) for m in tar.getmembers() if not m.name.endswith("adapter.yaml")]
        with tarfile.open(archive, "w:gz") as tar:
            for member, data in members:
                tar.addfile(member, io.BytesIO(data))
        digest = "sha256:" + hashlib.sha256(read(archive, "rb")).hexdigest()
        with open(os.path.join(release["dir"], "SHA256SUMS"), "w") as handle:
            handle.write("%s  sos-test-echo-0.1.0.tar.gz\n" % digest.split(":")[1])
        self.adapter_key.sign(release["dir"])
        self.github.publish(release["repository"], "0.1.0", release["dir"])
        self.refused(dict(release, digest=digest), "adapter.yaml is missing")

    def test_a_package_for_a_newer_cli(self):
        release = self.adapter("0.1.0", tag="newcli", edit=lambda t: t.replace("min: 0.1.0\n    below: 1.0.0",
                                                                              "min: 0.2.0\n    below: 1.0.0"))
        self.refused(release, "needs sos-adapter >= 0.2.0 and < 1.0.0, this is 0.1.0")

    def test_another_adapter_type(self):
        self.refused(self.good, "the package is adapter sos-test.echo, the manifest pins other.type",
                     adapter="other.type")

    def test_a_binding_the_package_does_not_speak(self):
        self.refused(self.good, "the package does not speak example.counters", binding="example.counters/main")

    def test_a_unit_running_as_root(self):
        release = self.adapter("0.1.0", tag="root", files={
            "units/serve.service": "[Service]\nExecStart=@RELEASE@/bin/sos-echo --serve\n"})
        self.refused(release, "no dynamic user")

    def test_a_root_user_even_with_a_dynamic_user(self):
        for setting in ("User=root", "User=0", "Group=root", "Group=0", "User=%u"):
            release = self.adapter("0.1.0", tag="root-" + setting.replace("=", "-").replace("%", "pct"), files={
                "units/serve.service": "[Service]\nDynamicUser=yes\n%s\nExecStart=@RELEASE@/bin/sos-echo --serve\n"
                                       % setting})
            self.refused(release, "root")

    def test_a_dynamic_user_switched_off_again(self):
        release = self.adapter("0.1.0", tag="dyn-off", files={
            "units/serve.service": "[Service]\nDynamicUser=yes\nDynamicUser=no\n"
                                   "ExecStart=@RELEASE@/bin/sos-echo --serve\n"})
        self.refused(release, "no dynamic user")

    def test_a_unit_that_starts_a_unit_of_the_host(self):
        release = self.adapter("0.1.0", tag="host-unit", files={
            "units/run.timer": "[Timer]\nOnCalendar=daily\nUnit=apt-daily.service\n"})
        self.refused(release, "Unit=apt-daily.service is not a unit of the package")

    def test_a_user_of_its_own_with_a_dynamic_user(self):
        self.pin(self.adapter("0.1.0", tag="own-user", files={
            "units/serve.service": "[Service]\nDynamicUser=yes\nUser=sos-echo\nGroup=sos-echo\n"
                                   "ExecStart=@RELEASE@/bin/sos-echo --serve\n"}))
        self.sos(self.INSTANCE, "install", expect=0)

    def test_a_privileged_command_prefix(self):
        release = self.adapter("0.1.0", tag="plus", files={
            "units/serve.service": "[Service]\nDynamicUser=yes\nExecStartPre=+/bin/true\n"
                                   "ExecStart=@RELEASE@/bin/sos-echo --serve\n"})
        self.refused(release, "a privileged command prefix")

    def test_capabilities(self):
        release = self.adapter("0.1.0", tag="caps", files={
            "units/serve.service": "[Service]\nDynamicUser=yes\nAmbientCapabilities=CAP_NET_ADMIN\n"
                                   "ExecStart=@RELEASE@/bin/sos-echo --serve\n"})
        self.refused(release, "AmbientCapabilities= is not allowed")

    def test_an_unknown_placeholder(self):
        release = self.adapter("0.1.0", tag="placeholder", files={
            "units/serve.service": "[Service]\nDynamicUser=yes\nExecStart=@ROOT@/bin/sh\n"})
        self.refused(release, "unknown placeholder @ROOT@")

    def test_a_runtime_the_host_lacks(self):
        release = self.adapter("0.1.0", tag="runtime", edit=lambda t: t.replace("commands: [sh]",
                                                                                "commands: [no-such-command-here]"))
        self.refused(release, "the command no-such-command-here is missing")

    def test_another_host(self):
        self.pin(self.good)
        self.deployment(host="other")
        self.assertIn("is the manifest of host other", self.unchanged(lambda: self.sos("list", expect=1)).stdout)

    def test_an_unknown_deployment_manifest_version(self):
        self.deployment(schema="sos-adapter/deployment/v2")
        done = self.unchanged(lambda: self.sos("list", expect=1))
        self.assertIn("manifest version sos-adapter/deployment/v2 is not supported", done.stdout)

    def test_an_instance_not_in_the_manifest(self):
        self.assertIn("is not in the deployment manifest", self.unchanged(lambda: self.sos("other", "install", expect=1)).stdout)

    def test_check_and_plan_need_no_lock_and_change_nothing(self):
        self.pin(self.good)
        lock = os.path.join(self.root, "var", "lib", "sos-adapter", "lock")
        with open(lock, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.unchanged(lambda: self.sos(self.INSTANCE, "update", "check", expect=3))
            self.unchanged(lambda: self.sos(self.INSTANCE, "status", expect=0))
            self.unchanged(lambda: self.sos(self.INSTANCE, "validate", expect=0))
            self.unchanged(lambda: self.sos("list", expect=0))


if __name__ == "__main__":
    unittest.main()
