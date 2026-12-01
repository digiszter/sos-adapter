"""Automatic updates on a scratch host: the CLI's own timer, the fast-forward pull of the deployment clone (a real git
repository with a bare origin), the manifest's mode and window, the update of the CLI and the instances, and every
failure that leaves the clone and the installation as they were."""

import fcntl
import json
import os
import subprocess

from fakes import HostCase, read
from test_cli import BROKEN

ALWAYS = ("automatic", ["00:00-23:59"])


class AutoCase(HostCase):
    """A host whose deployment manifest comes from a git clone: merge() is a merged pull request on the origin."""

    def setUp(self):
        super().setUp()
        self.env["SOS_ADAPTER_CLOCK"] = "10:00"
        self.env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.org", GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@example.org", GIT_CONFIG_NOSYSTEM="1", HOME=self.tmp)
        self.origin = os.path.join(self.tmp, "origin.git")
        self.work = os.path.join(self.tmp, "work")
        self.clone = os.path.join(self.root, "srv", "deployment")
        self.git(self.tmp, "init", "--quiet", "--bare", self.origin)
        self.git(self.origin, "symbolic-ref", "HEAD", "refs/heads/main")
        self.git(self.tmp, "clone", "--quiet", self.origin, self.work)
        self.pins["cli"] = self.cli("0.2.0")
        self.updates = None
        self.merge()
        self.git(self.tmp, "clone", "--quiet", self.origin, self.clone)

    def git(self, where, *args):
        done = subprocess.run(["git", "-C", where] + list(args), env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual(done.returncode, 0, done.stdout)
        return done.stdout.strip()

    def deployment(self, **kw):
        """The manifest as merged on the origin (the host sees it only by pulling)."""
        self.merge(**kw)

    def merge(self, text=None, **kw):
        kw.setdefault("updates", self.updates)
        path = os.path.join(self.work, "hosts", self.HOST + ".yaml")
        self.write(path, text if text is not None else self.manifest_text(**kw))
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "--quiet", "--allow-empty", "-m", "a merged pin")
        self.git(self.work, "push", "--quiet", "origin", "HEAD:main")

    def head(self):
        return self.git(self.clone, "rev-parse", "HEAD")

    def running(self, version="0.1.0", updates=ALWAYS):
        """The CLI bootstrapped (by hand, from the manifest pulled by hand) and an instance installed and running."""
        self.updates = updates
        self.pins["instances"][self.INSTANCE] = {k: self.adapter(version)[k] for k in ("repository", "version",
                                                                                         "digest")}
        self.merge()
        self.git(self.clone, "pull", "--quiet", "--ff-only")
        self.bootstrap_from_clone()
        self.sos(self.INSTANCE, "install", expect=0)
        self.fill_env()
        self.sos(self.INSTANCE, "install", expect=0)
        self.assertEqual(self.current(), version)

    def bootstrap_from_clone(self, expect=0):
        return self.run_cli("self", "install", "--host", self.HOST, "--deployment", "/srv/deployment/hosts/trial.yaml",
                            "--api", self.github.url, expect=expect)

    def unchanged_installation(self, action):
        """action() changes neither the installed versions, nor the units, nor the systemd state."""
        releases = os.path.join(self.root, "opt", "sos-adapter", "adapters", self.INSTANCE, "releases")
        before = (sorted(os.listdir(releases)), self.current(), read(self.state))
        result = action()
        self.assertEqual((sorted(os.listdir(releases)), self.current(), read(self.state)), before)
        return result

    def auto(self, expect):
        return self.sos("auto", "run", expect=expect)

    def status(self):
        return json.loads(self.sos("auto", "status", "--json", expect=0).stdout)


class Timer(AutoCase):
    def test_the_cli_brings_its_timer_and_a_rollback_below_0_2_0_removes_it(self):
        self.pins["cli"] = self.cli("0.1.9")
        self.merge()
        self.git(self.clone, "pull", "--quiet", "--ff-only")
        self.bootstrap_from_clone()
        timer = os.path.join(self.root, "etc", "systemd", "system", "sos-adapter-update.timer")
        self.assertFalse(os.path.exists(timer))
        self.pins["cli"] = self.cli("0.2.0")
        self.merge()
        self.git(self.clone, "pull", "--quiet", "--ff-only")
        self.assertIn("enabled the automatic update timer", self.sos("self", "update", "apply", expect=0).stdout)
        self.assertIn("OnCalendar=*:0/15", read(timer))
        service = read(os.path.join(self.root, "etc", "systemd", "system", "sos-adapter-update.service"))
        self.assertIn("ExecStart=/usr/local/sbin/sos-adapter auto run", service)
        self.assertIn("Type=oneshot", service)
        self.assertEqual(self.systemd()["sos-adapter-update.timer"], {"enabled": True, "active": "active"})
        # The operator switched the timer off: a later CLI switch keeps it off.
        self.set_unit("sos-adapter-update.timer", enabled=False, active="inactive")
        self.sos("self", "rollback", expect=0)
        self.assertFalse(os.path.exists(timer))
        self.sos("self", "rollback", "0.2.0", expect=0)
        self.assertTrue(os.path.exists(timer))

    def test_a_run_installs_a_missing_timer(self):
        # An update made by a CLI before 0.2.0 leaves 0.2.0 active without its timer.
        self.running()
        units = os.path.join(self.root, "etc", "systemd", "system")
        for ext in (".service", ".timer"):
            os.remove(os.path.join(units, "sos-adapter-update" + ext))
        self.set_unit("sos-adapter-update.timer", enabled=False, active="inactive")
        self.assertIn("enabled the automatic update timer", self.auto(0).stdout)
        self.assertEqual(self.systemd()["sos-adapter-update.timer"], {"enabled": True, "active": "active"})
        self.assertNotIn("enabled the automatic update timer", self.auto(0).stdout)

    def test_no_switch_to_a_cli_that_cannot_read_the_updates_key(self):
        self.running()
        self.pins["cli"] = self.cli("0.1.9")
        self.merge()
        self.git(self.clone, "pull", "--quiet", "--ff-only")
        done = self.unchanged(lambda: self.sos("self", "update", "apply", expect=1))
        self.assertIn("does not read the manifest's `updates`", done.stdout)
        self.assertIn("does not read the manifest's `updates`", self.auto(1).stdout)
        self.assertEqual(self.sos("--version", expect=0).stdout.strip(), "sos-adapter 0.2.0")

    def test_auto_is_a_command_not_an_instance(self):
        self.pins["instances"]["auto"] = dict(self.adapter("0.1.0"))
        self.merge()
        self.git(self.clone, "pull", "--quiet", "--ff-only")
        self.assertIn("auto is a command of sos-adapter", self.bootstrap_from_clone(expect=1).stdout)


class Manual(AutoCase):
    def test_manual_mode_pulls_and_applies_nothing(self):
        self.running(updates=None)
        self.pin(self.adapter("0.1.1"))
        before = self.head()
        out = self.unchanged_installation(lambda: self.auto(0)).stdout
        self.assertNotEqual(self.head(), before)
        self.assertIn("echo: 0.1.0 -> 0.1.1 pending; updates are manual", out)
        self.assertEqual(self.current(), "0.1.0")
        status = self.status()
        self.assertEqual((status["mode"], status["last_run"]["result"]), ("manual", "manual"))
        self.assertEqual(status["pending"][0]["pinned"], "0.1.1")
        self.assertIn("updates: manual", self.sos("list", expect=0).stdout)

    def test_a_manual_host_without_a_clone_is_left_alone(self):
        self.running(updates=None)
        os.rename(os.path.join(self.clone, ".git"), os.path.join(self.tmp, "moved.git"))
        self.unchanged_installation(lambda: self.auto(0))



class Automatic(AutoCase):
    def test_a_merged_pin_is_applied_and_then_there_is_nothing_to_do(self):
        self.running()
        spool = os.path.join(self.root, "var", "lib", "sos-adapter-echo", "spool", "runs.log")
        self.write(spool, "a collected run\n")
        self.pin(self.adapter("0.1.1"))
        out = self.auto(0).stdout
        self.assertIn("pulled the deployment manifest", out)
        self.assertIn("switching echo: 0.1.0 -> 0.1.1", out)
        self.assertEqual(self.current(), "0.1.1")
        self.assertEqual(read(spool), "a collected run\n")
        self.assertEqual(self.systemd()[self.unit("serve.service")]["active"], "active")
        status = self.status()
        self.assertEqual(status["last_run"]["result"], "ok")
        self.assertEqual(status["last_run"]["items"], [{"what": "echo", "from": "0.1.0", "to": "0.1.1",
                                                        "result": "updated"}])
        self.assertEqual(status["pending"], [])
        self.unchanged_installation(lambda: self.auto(0))
        status = self.status()
        self.assertEqual(status["last_run"]["result"], "nothing to do")
        self.assertEqual(len(status["history"]), 1)
        self.assertIn("last automatic run", self.sos("list", expect=0).stdout)

    def test_only_inside_the_window(self):
        self.running(updates=("automatic", ["22:00-02:00"]))
        self.pin(self.adapter("0.1.1"))
        self.env["SOS_ADAPTER_CLOCK"] = "21:59"
        self.assertIn("outside the update window 22:00-02:00", self.unchanged_installation(lambda: self.auto(0)).stdout)
        self.assertEqual(self.status()["last_run"]["result"], "outside the window")
        self.env["SOS_ADAPTER_CLOCK"] = "02:00"
        self.unchanged_installation(lambda: self.auto(0))
        self.env["SOS_ADAPTER_CLOCK"] = "01:59"
        self.auto(0)
        self.assertEqual(self.current(), "0.1.1")

    def test_the_cli_first_then_the_instances_by_the_new_cli(self):
        self.running()
        self.pins["cli"] = self.cli("0.2.1")
        self.pin(self.adapter("0.1.1"))
        out = self.auto(0).stdout
        self.assertIn("sos-adapter 0.2.1 is the active version (it was: 0.2.0)", out)
        self.assertEqual(self.sos("--version", expect=0).stdout.strip(), "sos-adapter 0.2.1")
        self.assertEqual(self.current(), "0.1.1")
        history = self.status()["history"]
        self.assertEqual([(i["what"], i["result"]) for run in history for i in run["items"]],
                         [("self", "updated"), ("echo", "updated")])

    def test_a_release_of_another_signer_changes_nothing_and_is_tried_again(self):
        self.running()
        self.pin(self.adapter("0.1.1", tag="other", key=self.other_key))
        for _ in range(2):
            done = self.unchanged_installation(lambda: self.auto(1))
            self.assertIn("not signed by", done.stdout)
        self.assertEqual(self.status()["last_run"]["items"][0]["result"], "failed")

    def test_one_release_failing_its_check_holds_back_every_update_of_the_run(self):
        self.running()
        self.pins["cli"] = self.cli("0.2.1")
        self.pin(self.adapter("0.1.1", tag="other", key=self.other_key))
        for _ in range(2):
            done = self.auto(1)
            self.assertIn("not signed by", done.stdout)
            self.assertIn("nothing was applied: echo failed its check", done.stdout)
            self.assertEqual(self.sos("--version", expect=0).stdout.strip(), "sos-adapter 0.2.0")
            self.assertEqual(self.current(), "0.1.0")
            self.assertEqual([(i["what"], i["result"]) for i in self.status()["last_run"]["items"]],
                             [("self", "not applied: echo failed its check"), ("echo", "failed")])
        self.pin(self.adapter("0.1.2"))
        self.auto(0)
        self.assertEqual(self.sos("--version", expect=0).stdout.strip(), "sos-adapter 0.2.1")
        self.assertEqual(self.current(), "0.1.2")

    def test_a_broken_release_rolls_back_and_is_not_tried_again_until_a_new_pin(self):
        self.running()
        self.pin(self.adapter("0.1.1", tag="broken", files=BROKEN))
        done = self.auto(1)
        self.assertIn("rolled back to 0.1.0", done.stdout)
        self.assertEqual(self.current(), "0.1.0")
        self.assertEqual(self.systemd()[self.unit("serve.service")]["active"], "active")
        calls = len(self.calls())
        done = self.unchanged_installation(lambda: self.auto(1))
        self.assertIn("failed at", done.stdout)
        self.assertEqual([c for c in self.calls()[calls:] if c[0] not in ("is-enabled", "is-active",
                                                                          "daemon-reload")], [])
        status = self.status()
        self.assertEqual(status["last_run"]["items"][0]["result"], "failed before, not tried again")
        self.assertTrue(status["pending"][0]["failed"])
        self.pin(self.adapter("0.1.2"))
        self.auto(0)
        self.assertEqual(self.current(), "0.1.2")
        self.assertEqual(self.status()["pending"], [])

    def test_an_update_by_hand_clears_a_failed_pin(self):
        self.running()
        self.pin(self.adapter("0.1.1", tag="broken", files=BROKEN))
        self.auto(1)
        self.pin(self.adapter("0.1.0"))
        self.auto(0)
        self.assertEqual(json.loads(read(os.path.join(self.root, "var", "lib", "sos-adapter", "auto.json")))["failed"],
                         {})

    def test_a_history_that_is_not_a_fast_forward_changes_nothing(self):
        self.running()
        before = self.head()
        self.git(self.work, "reset", "--quiet", "--hard", "HEAD~1")
        self.pins["instances"][self.INSTANCE] = dict(self.adapter("0.1.1"))
        self.write(os.path.join(self.work, "hosts", self.HOST + ".yaml"), self.manifest_text(updates=ALWAYS))
        self.git(self.work, "commit", "--quiet", "-am", "a rewritten history")
        self.git(self.work, "push", "--quiet", "--force", "origin", "HEAD:main")
        done = self.unchanged_installation(lambda: self.auto(1))
        self.assertIn("is not a fast-forward", done.stdout)
        self.assertEqual(self.head(), before)

    def test_local_changes_in_the_clone_change_nothing(self):
        self.running()
        before = self.head()
        self.pin(self.adapter("0.1.1"))
        path = os.path.join(self.clone, "hosts", self.HOST + ".yaml")
        self.write(path, read(path) + "# a local edit\n")
        self.assertIn("has local changes", self.unchanged_installation(lambda: self.auto(1)).stdout)
        self.assertEqual(self.head(), before)

    def test_a_merged_manifest_the_cli_refuses_is_not_pulled(self):
        self.running()
        before = self.head()
        self.pin(self.adapter("0.1.1"))
        self.merge(host="another-host")
        done = self.unchanged_installation(lambda: self.auto(1))
        self.assertIn("the merged manifest is refused", done.stdout)
        self.assertEqual(self.head(), before)
        self.merge(updates=("automatic", []))
        self.assertIn("needs a window", self.unchanged_installation(lambda: self.auto(1)).stdout)
        self.assertEqual(self.head(), before)

    def test_another_operation_holding_the_lock_is_no_failure(self):
        self.running()
        self.pin(self.adapter("0.1.1"))
        with open(os.path.join(self.root, "var", "lib", "sos-adapter", "lock"), "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.assertIn("the next run tries again", self.unchanged_installation(lambda: self.auto(0)).stdout)
        self.assertEqual(self.status()["last_run"]["result"], "busy")
        self.auto(0)
        self.assertEqual(self.current(), "0.1.1")

    def test_an_instance_not_installed_is_left_to_its_operator(self):
        self.running()
        self.pins["instances"]["second"] = dict(self.adapter("0.1.0"))
        self.merge()
        self.unchanged_installation(lambda: self.auto(0))
        self.assertFalse(os.path.exists(os.path.join(self.root, "opt", "sos-adapter", "adapters", "second")))
