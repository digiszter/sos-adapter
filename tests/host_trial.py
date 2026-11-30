#!/usr/bin/env python3
"""The host trial: sos-adapter on a real systemd host, as root, with the synthetic test adapter.

    sudo python3 tests/host_trial.py

Only for a throwaway machine (the CI runner, a test VM or container): it installs into /opt/sos-adapter,
/etc/sos-adapter, /usr/local/sbin and /etc/systemd/system, and leaves them there. Its releases are built from this
repository, signed with a key made for the trial and served by a fake GitHub on 127.0.0.1; nothing leaves the machine.

It bootstraps the CLI, installs the test adapter, fills in its settings, updates it while a collection runs, has a
broken release roll back by itself, refuses a switch while a unit does not stop, keeps a broken release that wrote a
new state format from being rolled back over it, rolls back by hand, updates the CLI itself and rolls it back, then
uninstalls the adapter: the settings and the state stay. The adapter's processes run under a dynamic user, never as
root.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import fakes  # noqa: E402

HOST, INSTANCE = "trial", "echo"
DEPLOYMENT = "/srv/sos-deployment/hosts/%s.yaml" % HOST
ENV = "/etc/sos-adapter/instances/%s/env" % INSTANCE
SPOOL = "/var/lib/sos-adapter-%s/spool/runs.log" % INSTANCE
SBIN = "/usr/local/sbin/sos-adapter"
UNIT = "sos-%s_%%s" % INSTANCE


def step(text):
    print("\n== " + text, flush=True)


def run(*argv, expect=0):
    done = subprocess.run(list(argv), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    print("$ %s  (exit %d)\n%s" % (" ".join(argv), done.returncode, done.stdout.rstrip()), flush=True)
    if expect is not None and done.returncode != expect:
        raise SystemExit("FAILED: exit %d, expected %d" % (done.returncode, expect))
    return done.stdout


def check(condition, text):
    if not condition:
        raise SystemExit("FAILED: " + text)
    print("ok: " + text, flush=True)


def active(unit):
    return subprocess.run(["systemctl", "is-active", unit], stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()


def enabled(unit):
    return subprocess.run(["systemctl", "is-enabled", unit], stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()


def current():
    return os.path.basename(os.readlink("/opt/sos-adapter/adapters/%s/current" % INSTANCE))


def snapshot():
    out = {}
    for top in ("/opt/sos-adapter", "/etc/sos-adapter", "/usr/local/sbin", "/var/lib/sos-adapter"):
        if os.path.isdir(top):
            out.update({top + "/" + k: v for k, v in fakes.tree(top).items()})
    out["units"] = sorted(u for u in os.listdir("/etc/systemd/system") if u.startswith("sos-"))
    out["states"] = {u: (active(u), enabled(u)) for u in out["units"]}
    return out


def runs():
    if not os.path.exists(SPOOL):
        return []
    with open(SPOOL) as handle:
        return handle.read().splitlines()


def write_manifest(cli, adapter):
    lines = ["schema: sos-adapter/deployment/v1", "host: " + HOST, "cli:",
             "  repository: %s" % cli["repository"], "  version: %s" % cli["version"], "  digest: %s" % cli["digest"],
             "instances:", "  %s:" % INSTANCE, "    adapter: sos-test.echo", "    binding: test.echo/trial",
             "    repository: %s" % adapter["repository"], "    version: %s" % adapter["version"],
             "    digest: %s" % adapter["digest"]]
    os.makedirs(os.path.dirname(DEPLOYMENT), exist_ok=True)
    with open(DEPLOYMENT, "w") as handle:
        handle.write("\n".join(lines) + "\n")


def main():
    if os.geteuid() != 0:
        raise SystemExit("run it as root, on a throwaway host")
    if os.path.exists("/etc/sos-adapter") or os.path.exists("/opt/sos-adapter"):
        raise SystemExit("sos-adapter is installed here already: the trial needs a clean host")
    work = tempfile.mkdtemp(prefix="sos-adapter-trial-")
    github = fakes.FakeGitHub()
    try:
        trial(work, github)
    finally:
        github.close()
        shutil.rmtree(work, ignore_errors=True)
    print("\nHOST TRIAL PASSED")


def trial(work, github):
    step("releases: the CLI 0.1.0 and 0.1.1, the test adapter 0.1.0, 0.2.0, a broken 0.3.0 and a broken 0.4.0 that "
         "writes the state format 2, signed by trial keys")
    os.makedirs(os.path.join(work, "keys", "adapter"))
    cli_key = fakes.Key(os.path.join(work, "keys"), "release@sos-adapter")
    adapter_key = fakes.Key(os.path.join(work, "keys", "adapter"), "release@sos-test-echo")
    releases = {}
    for version in ("0.1.0", "0.1.1"):
        out = os.path.join(work, "cli-" + version)
        releases["cli", version] = {"repository": "digiszter/sos-adapter", "version": version,
                                    "digest": fakes.cli_release(out, version, cli_key)}
        github.publish("digiszter/sos-adapter", version, out)
    broken = fakes.read(os.path.join(fakes.REPO, "examples", "test-adapter", "bin", "sos-echo")) \
        .replace("BROKEN = False", "BROKEN = True")
    state2 = lambda text: text.replace("  version: 1\n  reads: [1]", "  version: 2\n  reads: [1, 2]")  # noqa: E731
    for version, files, edit in (("0.1.0", None, None), ("0.2.0", None, None), ("0.3.0", {"bin/sos-echo": broken}, None),
                                 ("0.4.0", {"bin/sos-echo": broken}, state2)):
        out = os.path.join(work, "echo-" + version)
        releases["echo", version] = {"repository": "digiszter/sos-test-echo", "version": version,
                                     "digest": fakes.adapter_release(out, version, adapter_key, files=files, edit=edit)}
        github.publish("digiszter/sos-test-echo", version, out)

    step("bootstrap: the host's trust anchors (placed by the operator), the manifest, sos-adapter self install")
    os.makedirs("/etc/sos-adapter/trust")
    with open("/etc/sos-adapter/trust/digiszter__sos-adapter.allowed_signers", "w") as handle:
        handle.write(cli_key.allowed())
    with open("/etc/sos-adapter/trust/digiszter__sos-test-echo.allowed_signers", "w") as handle:
        handle.write(adapter_key.allowed())
    write_manifest(releases["cli", "0.1.0"], releases["echo", "0.1.0"])
    run(sys.executable, fakes.CLI, "self", "install", "--host", HOST, "--deployment", DEPLOYMENT, "--api", github.url)
    check(run(SBIN, "--version").strip() == "sos-adapter 0.1.0", "the installed CLI is 0.1.0")
    run(SBIN, "list")

    step("install: the settings are made from the example, the units wait for them")
    before = snapshot()
    run(SBIN, INSTANCE, "update", "check", expect=3)
    run(SBIN, INSTANCE, "update", "plan")
    check(snapshot() == before, "check and plan changed nothing")
    run(SBIN, INSTANCE, "install")
    check(os.stat(ENV).st_mode & 0o777 == 0o600, "the settings file is root 0600")
    check(active(UNIT % "serve.service") != "active", "the daemon waits for the settings")
    run(SBIN, INSTANCE, "validate", expect=1)
    with open(ENV, "w") as handle:
        handle.write("SOS_TOKEN=trial-token\nECHO_SECONDS=0\n")
    run(SBIN, INSTANCE, "install")
    check(active(UNIT % "serve.service") == "active", "the daemon runs")
    check(active(UNIT % "run.timer") == "active", "the timer runs")
    run("systemctl", "start", UNIT % "run.service")
    check(runs() and runs()[-1].split()[1:] == ["0.1.0", "test.echo/trial"], "a collection run of 0.1.0 wrote its spool")
    owner = os.stat(os.path.realpath(SPOOL)).st_uid
    check(owner != 0, "the adapter ran as a dynamic user (uid %d), not as root" % owner)
    run(SBIN, INSTANCE, "validate")
    run(SBIN, INSTANCE, "status")
    run(SBIN, INSTANCE, "logs", "-n", "5")

    step("update to 0.2.0 while a collection runs: it ends first, then the switch")
    with open(ENV, "w") as handle:
        handle.write("SOS_TOKEN=trial-token\nECHO_SECONDS=6\n")
    write_manifest(releases["cli", "0.1.0"], releases["echo", "0.2.0"])
    before = snapshot()
    run(SBIN, INSTANCE, "update", "check", expect=3)
    run(SBIN, INSTANCE, "update", "plan")
    check(snapshot() == before, "check and plan changed nothing")
    count = len(runs())
    run("systemctl", "start", "--no-block", UNIT % "run.service")
    time.sleep(1)
    out = run(SBIN, INSTANCE, "update", "apply")
    check("waiting for the running" in out, "the update waited for the running collection")
    check(len(runs()) == count + 1 and runs()[-1].split()[1] == "0.1.0", "the collection of 0.1.0 finished")
    check(current() == "0.2.0", "0.2.0 is active")
    check(active(UNIT % "serve.service") == "active" and active(UNIT % "run.timer") == "active", "the units run again")
    with open(ENV, "w") as handle:
        handle.write("SOS_TOKEN=trial-token\nECHO_SECONDS=0\n")
    run("systemctl", "start", UNIT % "run.service")
    check(runs()[-1].split()[1] == "0.2.0", "a collection run of 0.2.0")

    step("a broken 0.3.0: the switch fails, 0.2.0 comes back by itself")
    write_manifest(releases["cli", "0.1.0"], releases["echo", "0.3.0"])
    env = fakes.read(ENV)
    spool = runs()
    out = run(SBIN, INSTANCE, "update", "apply", expect=1)
    check("rolled back to 0.2.0: it runs as before the update" in out, "rolled back by itself")
    check(current() == "0.2.0", "0.2.0 is active")
    check(active(UNIT % "serve.service") == "active" and active(UNIT % "run.timer") == "active", "the units run again")
    check(fakes.read(ENV) == env and runs() == spool, "the settings and the spool are unchanged")

    step("a unit that does not stop (RefuseManualStop=, an operator's drop-in): the switch is refused, nothing changes")
    dropin = "/etc/systemd/system/%s.d" % (UNIT % "serve.service")
    os.makedirs(dropin)
    with open(os.path.join(dropin, "trial.conf"), "w") as handle:
        handle.write("[Unit]\nRefuseManualStop=yes\n")
    run("systemctl", "daemon-reload")
    write_manifest(releases["cli", "0.1.0"], releases["echo", "0.1.0"])
    before = snapshot()
    out = run(SBIN, INSTANCE, "rollback", expect=1)
    check("nothing was rolled back, the units run as before" in out, "the rollback was refused")
    out = run(SBIN, INSTANCE, "uninstall", expect=1)
    check("nothing was removed" in out, "the uninstall was refused")
    check(current() == "0.2.0", "0.2.0 is still active")
    check(active(UNIT % "serve.service") == "active" and active(UNIT % "run.timer") == "active", "the units run")
    check(snapshot() == before, "nothing changed")
    shutil.rmtree(dropin)
    run("systemctl", "daemon-reload")

    step("a broken 0.4.0 that writes the state format 2: no rollback to a version that reads format 1 only")
    write_manifest(releases["cli", "0.1.0"], releases["echo", "0.4.0"])
    out = run(SBIN, INSTANCE, "update", "apply", expect=1)
    check("no automatic rollback; the units are stopped" in out, "no automatic rollback")
    check(current() == "0.4.0" and active(UNIT % "serve.service") != "active", "0.4.0 is stopped")
    out = run(SBIN, INSTANCE, "rollback", "0.2.0", expect=1)
    check("may be in format 2" in out, "no rollback by hand without the state's format")
    check(current() == "0.4.0" and active(UNIT % "serve.service") != "active", "nothing was started")
    run(SBIN, INSTANCE, "rollback", "0.2.0", "--state-format", "1")
    check(current() == "0.2.0" and active(UNIT % "serve.service") == "active" and active(UNIT % "run.timer") == "active",
          "with the operator's word on the state, 0.2.0 runs as before the update")

    step("rollback by hand to 0.1.0, then update again")
    write_manifest(releases["cli", "0.1.0"], releases["echo", "0.2.0"])
    run(SBIN, INSTANCE, "rollback", "0.1.0")
    check(current() == "0.1.0" and active(UNIT % "serve.service") == "active", "0.1.0 runs")
    run(SBIN, INSTANCE, "update", "apply")
    check(current() == "0.2.0" and active(UNIT % "serve.service") == "active", "0.2.0 runs")

    step("the CLI updates itself, the adapter is not touched")
    write_manifest(releases["cli", "0.1.1"], releases["echo", "0.2.0"])
    adapter = fakes.tree("/opt/sos-adapter/adapters")
    run(SBIN, "self", "update", "check", expect=3)
    run(SBIN, "self", "update", "plan")
    run(SBIN, "self", "update", "apply")
    check(run(SBIN, "--version").strip() == "sos-adapter 0.1.1", "the CLI is 0.1.1")
    check(fakes.tree("/opt/sos-adapter/adapters") == adapter, "the adapter is unchanged")
    run(SBIN, "self", "rollback")
    check(run(SBIN, "--version").strip() == "sos-adapter 0.1.0", "the CLI is 0.1.0 again")
    run(SBIN, "self", "update", "apply")

    step("uninstall: the units and the program go, the settings and the state stay")
    run(SBIN, INSTANCE, "uninstall")
    check(not [u for u in os.listdir("/etc/systemd/system") if u.startswith("sos-")], "no unit is left")
    check(not os.path.exists("/opt/sos-adapter/adapters/" + INSTANCE), "the program is removed")
    check(fakes.read(ENV).startswith("SOS_TOKEN=trial-token"), "the settings are kept")
    check(runs()[:len(spool)] == spool, "the spool is kept")
    print(json.dumps(json.loads(run(SBIN, "list", "--json")), indent=1))


if __name__ == "__main__":
    main()
