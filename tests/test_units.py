"""The unit rules, read as systemd reads a unit file: no service of a package runs as root (or as another existing
user), none starts the host's units. Where systemd-analyze can check a unit offline, systemd itself is the judge:
every service the CLI accepts runs under a transient non-root user."""

import os
import shutil
import subprocess
import tempfile
import unittest

from fakes import cli

OWN = ["sos-echo_serve.service", "sos-echo_run.service", "sos-echo_run.timer"]
BASE = "[Unit]\nDescription=t\n\n[Service]\nExecStart=/bin/true\n"

# A service unit text, and whether the CLI accepts it.
SERVICES = [
    (BASE + "DynamicUser=yes\n", True),
    (BASE + "DynamicUser=yes\nUser=sos-echo\nGroup=sos-echo\n", True),
    (BASE + "DynamicUser=on\n", True),
    (BASE + "DynamicUser=TRUE\n", True),
    (BASE + "DynamicUser=no\nDynamicUser=yes\n", True),
    (BASE + "DynamicUser=yes\nUser=root\nUser=\n", True),
    ("[Service]\nDynamicUser=\\\n  yes\nExecStart=\\\n  /bin/true\n", True),
    (BASE, False),
    (BASE + "DynamicUser=yes\nDynamicUser=no\n", False),
    (BASE + "DynamicUser=yes\nDynamicUser=\n", False),
    (BASE + "DynamicUser=yes\nDynamicUser=maybe\n", False),
    (BASE + "DynamicUser=yes\nUser=root\n", False),
    (BASE + "DynamicUser=yes\nUser=0\n", False),
    (BASE + "DynamicUser=yes\nUser=%u\n", False),
    (BASE + "DynamicUser=yes\nUser=daemon\n", False),
    (BASE + "DynamicUser=yes\nGroup=root\n", False),
    (BASE + "User=sos-echo\n", False),
    (BASE + "DynamicUser=yes\n# DynamicUser=no\n", True),
    (BASE + "DynamicUser=yes\n[Unit]\nDynamicUser=yes\n", False),
    ("[Unit]\nDynamicUser=yes\n[Service]\nExecStart=/bin/true\n", False),
    ("[service]\nDynamicUser=yes\nExecStart=/bin/true\n", False),
    ("DynamicUser=yes\n[Service]\nExecStart=/bin/true\n", False),
    (BASE + "DynamicUser=yes\\\nDynamicUser=no\n", False),
    (BASE + "DynamicUser=yes\nSupplementaryGroups=root\n", False),
    (BASE + "DynamicUser=yes\nAmbientCapabilities=CAP_NET_ADMIN\n", False),
    (BASE + "DynamicUser=yes\nPermissionsStartOnly=yes\n", False),
    (BASE + "DynamicUser=yes\nExecStartPre=+/bin/true\n", False),
    (BASE + "DynamicUser=yes\nExecStartPre=-!/bin/true\n", False),
    (BASE + "DynamicUser=yes\nExecStartPost=@:+/bin/true x\n", False),
    (BASE + "DynamicUser=yes\nExecStopPost=\\\n+/bin/true\n", False),
]

# Keys and values that are refused although a dynamic user is set: each acts on the host (a reboot, a root-opened
# file, another instance's secrets, the stop of the CLI) or on another unit.
DANGEROUS = [
    "[Unit]\nSuccessAction=reboot\n", "[Unit]\nFailureAction=poweroff\n", "[Unit]\nStartLimitAction=reboot-force\n",
    "[Unit]\nJobTimeoutAction=reboot\n", "[Unit]\nRefuseManualStop=yes\n", "[Unit]\nUpholds=ssh.service\n",
    "[Service]\nStandardOutput=file:/etc/cron.d/x\n", "[Service]\nStandardError=append:/root/x\n",
    "[Service]\nStandardInput=file:/etc/shadow\n", "[Service]\nLoadCredential=k:/etc/shadow\n",
    "[Service]\nEnvironmentFile=/etc/sos-adapter/instances/other/env\n", "[Service]\nStateDirectory=sos-adapter-other\n",
    "[Service]\nBindPaths=/etc\n", "[Service]\nReadWritePaths=/etc\n", "[Service]\nSlice=system.slice\n",
    "[Service]\nNice=-20\n", "[Service]\nOOMScoreAdjust=-1000\n", "[Service]\nType=forking\n",
    "[Service]\nKillMode=none\n", "[Service]\nPAMName=login\n", "[Service]\nRootDirectory=/\n",
    "[Service]\nExecSearchPath=/tmp\n", "[Install]\nWantedBy=ssh.service\n", "[X-Vendor]\nKey=1\n",
]

OTHER = [
    ("sos-echo_serve.service", "[Unit]\nWants=network-online.target sos-echo_run.timer\nAfter=network-online.target\n"
                               "[Service]\nDynamicUser=yes\nExecStart=/bin/true\n[Install]\nWantedBy=multi-user.target\n",
     True),
    ("sos-echo_serve.service", "[Unit]\nWants=reboot.target\n[Service]\nDynamicUser=yes\nExecStart=/bin/true\n", False),
    ("sos-echo_serve.service", "[Unit]\nOnFailure=other.service\n[Service]\nDynamicUser=yes\nExecStart=/bin/true\n",
     False),
    ("sos-echo_serve.service", "[Unit]\nConflicts=ssh.service\n[Service]\nDynamicUser=yes\nExecStart=/bin/true\n",
     False),
    ("sos-echo_serve.service", "[Service]\nDynamicUser=yes\nExecStart=/bin/true\n[Install]\nAlias=ssh.service\n", False),
    ("sos-echo_serve.service", "[Service]\nDynamicUser=yes\nExecStart=/bin/true\n[Install]\nAlso=ssh.service\n", False),
    ("sos-echo_run.timer", "[Timer]\nOnCalendar=daily\n[Install]\nWantedBy=timers.target\n", True),
    ("sos-echo_run.timer", "[Timer]\nOnCalendar=daily\nUnit=sos-echo_run.service\n", True),
    ("sos-echo_run.timer", "[Timer]\nOnCalendar=daily\nUnit=apt-daily.service\n", False),
    ("sos-echo_run.timer", "[Timer]\nOnCalendar=daily\n[Service]\nExecStart=/bin/true\n", False),
]


class UnitRules(unittest.TestCase):
    def test_services(self):
        for text, accepted in SERVICES:
            with self.subTest(text=text):
                problems = cli.unit_problems("sos-echo_serve.service", text, OWN)
                self.assertEqual(problems == [], accepted, problems)

    def test_dependencies_timers_and_names(self):
        for name, text, accepted in OTHER:
            with self.subTest(name=name, text=text):
                problems = cli.unit_problems(name, text, OWN)
                self.assertEqual(problems == [], accepted, problems)

    def test_keys_that_act_on_the_host(self):
        for extra in DANGEROUS:
            with self.subTest(extra=extra):
                text = "[Service]\nDynamicUser=yes\nType=oneshot\nExecStart=/bin/true\n" + extra
                self.assertNotEqual(cli.unit_problems("sos-echo_serve.service", text, OWN), [])

    def test_a_success_action_that_reboots(self):
        text = "[Unit]\nSuccessAction=reboot\n[Service]\nDynamicUser=yes\nType=oneshot\nExecStart=/bin/true\n"
        self.assertIn("sos-echo_serve.service: SuccessAction= is not allowed in [Unit]",
                      cli.unit_problems("sos-echo_serve.service", text, OWN))

    def test_the_instance_own_settings_and_state(self):
        text = ("[Service]\nDynamicUser=yes\nExecStart=/bin/true\nEnvironmentFile=-/etc/sos-adapter/instances/echo/env\n"
                "StateDirectory=sos-adapter-echo\nStandardOutput=journal\n")
        self.assertEqual(cli.unit_problems("sos-echo_serve.service", text, OWN), [])

    def test_the_example_units(self):
        package = os.path.join(os.path.dirname(cli.__file__), "examples", "test-adapter", "units")
        for name in os.listdir(package):
            with open(os.path.join(package, name)) as handle:
                text = handle.read().replace("@INSTANCE@", "echo").replace("@RELEASE@", "/opt/r") \
                    .replace("@CONFIG@", "/etc/sos-adapter/instances/echo/env").replace("@STATE@", "sos-adapter-echo").replace("@BINDING@", "b")
            self.assertEqual(cli.unit_problems("sos-echo_" + name, text, OWN), [], name)


def offline_analyze():
    tool = shutil.which("systemd-analyze")
    if not tool:
        return None
    probe = subprocess.run([tool, "security", "--help"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
    return tool if "--offline" in probe.stdout else None


@unittest.skipUnless(offline_analyze(), "systemd-analyze security --offline is not available")
class SystemdAgrees(unittest.TestCase):
    """Every service unit text above that the CLI accepts, systemd runs under a transient non-root user."""

    def test_accepted_services_never_run_as_root(self):
        tool = offline_analyze()
        with tempfile.TemporaryDirectory() as tmp:
            checked = 0
            for number, (text, _) in enumerate(SERVICES):
                if cli.unit_problems("sos-echo_serve.service", text, OWN):
                    continue
                path = os.path.join(tmp, "sos-echo_t%d.service" % number)
                with open(path, "w") as handle:
                    handle.write(text)
                done = subprocess.run([tool, "security", "--offline=yes", "--no-pager", path], stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, universal_newlines=True)
                line = [l for l in done.stdout.splitlines() if "User=/DynamicUser=" in l]
                with self.subTest(text=text):
                    self.assertTrue(line and "transient non-root user" in line[0], done.stdout)
                checked += 1
            self.assertGreater(checked, 5)
            # systemd runs DynamicUser=yes followed by DynamicUser=no as root, and the CLI refuses it.
            path = os.path.join(tmp, "sos-echo_root.service")
            text = BASE + "DynamicUser=yes\nDynamicUser=no\n"
            with open(path, "w") as handle:
                handle.write(text)
            done = subprocess.run([tool, "security", "--offline=yes", "--no-pager", path], stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, universal_newlines=True)
            self.assertIn("Service runs as root user", done.stdout)
            self.assertNotEqual(cli.unit_problems("sos-echo_root.service", text, OWN), [])


if __name__ == "__main__":
    unittest.main()
