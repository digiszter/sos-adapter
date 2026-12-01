"""The tests' fakes: a signing key, release builders, a GitHub release server on the loopback, a scratch host.

Nothing leaves the machine: the releases are built from this repository and examples/test-adapter, signed with a key
made for the test, served on 127.0.0.1, and installed under a scratch root with a fake systemctl.
"""

import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
CLI = os.path.join(REPO, "sos-adapter")
TESTS = os.path.join(REPO, "tests")
sys.path.insert(0, os.path.join(REPO, "tools"))
import dist  # noqa: E402

cli = dist.cli_module()


class Key:
    """An Ed25519 release key of the test."""

    def __init__(self, directory, principal):
        self.path = os.path.join(directory, "key")
        self.principal = principal
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", principal, "-f", self.path], check=True)
        with open(self.path + ".pub") as handle:
            self.public = " ".join(handle.read().split()[:2])

    def allowed(self, principal=None):
        return '%s namespaces="file" %s\n' % (principal or self.principal, self.public)

    def sign(self, directory):
        sig = os.path.join(directory, "SHA256SUMS.sig")
        if os.path.exists(sig):
            os.remove(sig)
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", self.path, "-n", "file",
                        os.path.join(directory, "SHA256SUMS")], check=True)


def read(path, mode="r"):
    with open(path, mode) as handle:
        return handle.read()


def adapter_release(out, version, key, edit=None, files=None, name="sos-test-echo"):
    """A signed release of the test adapter: edit(text) changes adapter.yaml, files {path: text or None} the files."""
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "src")
        shutil.copytree(os.path.join(REPO, "examples", "test-adapter"), src)
        path = os.path.join(src, "adapter.yaml")
        text = re.sub(r"(?m)^version: .*$", "version: " + version, read(path))
        if edit:
            text = edit(text)
        with open(path, "w") as handle:
            handle.write(text)
        for rel, content in (files or {}).items():
            target = os.path.join(src, rel)
            if content is None:
                os.remove(target)
            else:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "w") as handle:
                    handle.write(content)
        archive, digest = dist.adapter(src, name, out, check=False)
    key.sign(out)
    return digest


def cli_release(out, version, key):
    """A signed release of this repository's sos-adapter as version `version`."""
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "src")
        os.makedirs(os.path.join(src, "schemas"))
        for rel in dist.CLI_FILES:
            shutil.copy(os.path.join(REPO, rel), os.path.join(src, rel))
        with open(os.path.join(src, "VERSION"), "w") as handle:
            handle.write(version + "\n")
        script = os.path.join(src, "sos-adapter")
        text = re.sub(r'(?m)^VERSION = "[^"]*"$', 'VERSION = "%s"' % version, read(script))
        with open(script, "w") as handle:
            handle.write(text)
        _, digest = dist.cli(src, out)
    key.sign(out)
    return digest


class FakeGitHub:
    """GitHub's release API on the loopback: releases/tags/v<V>, releases/assets/<id> (a redirect to the file)."""

    def __init__(self):
        self.releases = {}
        self.assets = {}
        self.requests = []
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                server.requests.append((self.path, self.headers.get("Authorization")))
                match = re.match(r"^/repos/([^/]+/[^/]+)/releases/tags/v([0-9.]+)$", self.path)
                if match and (match.group(1), match.group(2)) in server.releases:
                    return self.send(200, json.dumps(server.releases[(match.group(1), match.group(2))]).encode(),
                                     "application/json")
                match = re.match(r"^/repos/([^/]+/[^/]+)/releases/assets/([0-9]+)$", self.path)
                if match and int(match.group(2)) in server.assets:
                    if self.headers.get("Accept") != "application/octet-stream":
                        return self.send(415, b"{}", "application/json")
                    self.send_response(302)
                    self.send_header("Location", "%s/download/%s" % (server.url, match.group(2)))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                match = re.match(r"^/download/([0-9]+)$", self.path)
                if match and int(match.group(1)) in server.assets:
                    with open(server.assets[int(match.group(1))], "rb") as handle:
                        return self.send(200, handle.read(), "application/octet-stream")
                return self.send(404, b'{"message": "Not Found"}', "application/json")

            def send(self, code, body, kind):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def publish(self, repository, version, directory, draft=False, digests=None):
        """Every file of directory as an asset of release v<version>; GitHub's digest per asset, or digests[name]."""
        assets = []
        for name in sorted(os.listdir(directory)):
            asset_id = len(self.assets) + 1
            path = os.path.join(directory, name)
            self.assets[asset_id] = path
            with open(path, "rb") as handle:
                digest = "sha256:" + hashlib.sha256(handle.read()).hexdigest()
            assets.append({"id": asset_id, "name": name, "digest": (digests or {}).get(name, digest)})
        self.releases[(repository, version)] = {"tag_name": "v" + version, "draft": draft, "prerelease": False,
                                                "published_at": "2026-11-30T00:00:00Z", "assets": assets}

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def tree(root, skip=()):
    """Every path under root with its kind, mode and content (or link target)."""
    out = {}
    for base, dirs, files in os.walk(root):
        for name in dirs + files:
            path = os.path.join(base, name)
            rel = os.path.relpath(path, root)
            if any(rel == s or rel.startswith(s + "/") for s in skip):
                continue
            info = os.lstat(path)
            if os.path.islink(path):
                out[rel] = ("link", os.readlink(path))
            elif os.path.isdir(path):
                out[rel] = ("dir", oct(info.st_mode & 0o7777))
            else:
                with open(path, "rb") as handle:
                    out[rel] = ("file", oct(info.st_mode & 0o7777), hashlib.sha256(handle.read()).hexdigest())
    return out


class HostCase(unittest.TestCase):
    """A scratch host: the root, the trust anchors, the deployment manifest, the release server, a fake systemd."""

    HOST = "trial"
    INSTANCE = "echo"
    ADAPTER_REPO = "digiszter/sos-test-echo"

    @classmethod
    def setUpClass(cls):
        cls.keys_dir = tempfile.mkdtemp(prefix="sos-adapter-keys-")
        cls.key = Key(cls.keys_dir, "release@sos-adapter")
        os.makedirs(os.path.join(cls.keys_dir, "adapter"))
        cls.adapter_key = Key(os.path.join(cls.keys_dir, "adapter"), "release@sos-test-echo")
        os.makedirs(os.path.join(cls.keys_dir, "other"))
        cls.other_key = Key(os.path.join(cls.keys_dir, "other"), "release@sos-test-echo")
        cls.github = FakeGitHub()
        cls.built = {}

    @classmethod
    def tearDownClass(cls):
        cls.github.close()
        shutil.rmtree(cls.keys_dir)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sos-adapter-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = os.path.join(self.tmp, "root")
        self.releases = os.path.join(self.tmp, "releases")
        os.makedirs(self.root)
        self.state = os.path.join(self.tmp, "systemd.json")
        self.log = os.path.join(self.tmp, "systemctl.log")
        self.env = dict(os.environ, SOS_ADAPTER_ROOT=self.root, SOS_ADAPTER_SYSTEMCTL=os.path.join(TESTS, "fake-systemctl"),
                        SOS_ADAPTER_JOURNALCTL=os.path.join(TESTS, "fake-journalctl"), SOS_ADAPTER_VERIFY_WAIT="0",
                        FAKE_SYSTEMD_STATE=self.state, FAKE_SYSTEMD_LOG=self.log, PYTHONDONTWRITEBYTECODE="1")
        trust = os.path.join(self.root, "etc", "sos-adapter", "trust")
        os.makedirs(trust)
        self.write(os.path.join(trust, "digiszter__sos-adapter.allowed_signers"), self.key.allowed())
        self.write(os.path.join(trust, "digiszter__sos-test-echo.allowed_signers"), self.adapter_key.allowed())
        self.pins = {"cli": self.cli("0.1.0"), "instances": {}}

    # Releases (built once per class and version).
    def cli(self, version):
        key = ("cli", version)
        if key not in self.built:
            out = os.path.join(self.keys_dir, "cli-" + version)
            digest = cli_release(out, version, self.key)
            self.github.publish("digiszter/sos-adapter", version, out)
            self.built[key] = {"repository": "digiszter/sos-adapter", "version": version, "digest": digest, "dir": out}
        return self.built[key]

    def adapter(self, version, tag=None, edit=None, files=None, key=None, repository=None, **publish):
        """A test adapter release; `tag` names a variant (its own repository, so versions do not clash)."""
        repository = repository or (self.ADAPTER_REPO if not tag else "digiszter/sos-test-echo-" + tag)
        cache = (repository, version)
        if cache not in self.built:
            out = os.path.join(self.keys_dir, "%s-%s" % (repository.replace("/", "_"), version))
            digest = adapter_release(out, version, key or self.adapter_key, edit, files)
            self.github.publish(repository, version, out, **publish)
            self.built[cache] = {"repository": repository, "version": version, "digest": digest, "dir": out}
            if repository != self.ADAPTER_REPO:
                anchor = os.path.join(self.keys_dir, repository.replace("/", "__") + ".allowed_signers")
                self.write(anchor, self.adapter_key.allowed("release@" + repository.split("/")[1]))
        if repository != self.ADAPTER_REPO:
            source = os.path.join(self.keys_dir, repository.replace("/", "__") + ".allowed_signers")
            shutil.copy(source, os.path.join(self.root, "etc", "sos-adapter", "trust",
                                             repository.replace("/", "__") + ".allowed_signers"))
        return self.built[cache]

    # The host.
    def write(self, path, text, mode=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        if mode is not None:
            os.chmod(path, mode)

    def deployment(self, cli=None, instances=None, host=None, schema="sos-adapter/deployment/v1", updates=None):
        self.write(os.path.join(self.root, "srv", "deployment", "hosts", self.HOST + ".yaml"),
                   self.manifest_text(cli, instances, host, schema, updates))

    def manifest_text(self, cli=None, instances=None, host=None, schema="sos-adapter/deployment/v1", updates=None):
        """The deployment manifest; `updates` is (mode, [windows]) or None."""
        cli = cli or self.pins["cli"]
        lines = ["# the test host", "schema: " + schema, "host: " + (host or self.HOST), "cli:",
                 "  repository: " + cli["repository"], "  version: " + cli["version"], "  digest: " + cli["digest"]]
        if updates:
            lines += ["updates:", "  mode: " + updates[0]]
            if updates[1]:
                lines.append("  window: [%s]" % ", ".join('"%s"' % w for w in updates[1]))
        instances = self.pins["instances"] if instances is None else instances
        if not instances:
            lines.append("instances: {}")
        else:
            lines.append("instances:")
            for name, pin in instances.items():
                lines.append("  %s:" % name)
                lines.append("    adapter: " + pin.get("adapter", "sos-test.echo"))
                if pin.get("binding", "test.echo/trial") is not None:
                    lines.append("    binding: " + pin.get("binding", "test.echo/trial"))
                for k in ("repository", "version", "digest"):
                    lines.append("    %s: %s" % (k, pin[k]))
                if pin.get("signer"):
                    lines.append("    signer: " + pin["signer"])
        return "\n".join(lines) + "\n"

    def pin(self, release, **extra):
        self.pins["instances"][self.INSTANCE] = dict({k: release[k] for k in ("repository", "version", "digest")}, **extra)
        self.deployment()

    def conf(self):
        self.write(os.path.join(self.root, "etc", "sos-adapter", "sos-adapter.conf"),
                   "host=%s\ndeployment=/srv/deployment/hosts/%s.yaml\napi=%s\n" % (self.HOST, self.HOST, self.github.url))

    def run_cli(self, *args, program=None, expect=None):
        done = subprocess.run([sys.executable, program or CLI] + list(args), env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
        if expect is not None and done.returncode != expect:
            self.fail("sos-adapter %s: exit %d, expected %d:\n%s" % (" ".join(args), done.returncode, expect, done.stdout))
        return done

    def bootstrap(self):
        """The CLI's own pinned release installed, the host settings written: the start of every lifecycle test."""
        self.deployment()
        done = self.run_cli("self", "install", "--host", self.HOST, "--deployment",
                            "/srv/deployment/hosts/%s.yaml" % self.HOST, "--api", self.github.url, expect=0)
        return done

    @property
    def installed_cli(self):
        return os.path.join(self.root, "usr", "local", "sbin", "sos-adapter")

    def sos(self, *args, expect=None):
        """The installed CLI, as an operator runs it."""
        return self.run_cli(*args, program=self.installed_cli, expect=expect)

    def systemd(self):
        with open(self.state) as handle:
            return json.load(handle)["units"]

    def set_unit(self, unit, **values):
        state = json.loads(read(self.state)) if os.path.exists(self.state) else {"units": {}}
        state["units"].setdefault(unit, {"enabled": False, "active": "inactive"}).update(values)
        with open(self.state, "w") as handle:
            json.dump(state, handle)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as handle:
            return [line.split() for line in handle.read().splitlines()]

    def env_path(self):
        return os.path.join(self.root, "etc", "sos-adapter", "instances", self.INSTANCE, "env")

    def fill_env(self):
        self.write(self.env_path(), "# filled in by the operator\nSOS_TOKEN=test-token\nECHO_SECONDS=0\n", 0o600)

    def current(self, instance=None):
        path = os.path.join(self.root, "opt", "sos-adapter", "adapters", instance or self.INSTANCE, "current")
        return os.path.basename(os.readlink(path)) if os.path.islink(path) else None

    def unit(self, name):
        return "sos-%s_%s" % (self.INSTANCE, name)

    def unchanged(self, action):
        """action() leaves the root, the systemd state and the units as they were, and calls no changing systemctl."""
        before, state = tree(self.root), read(self.state) if os.path.exists(self.state) else None
        calls = len(self.calls())
        result = action()
        self.assertEqual(tree(self.root), before)
        self.assertEqual(read(self.state) if os.path.exists(self.state) else None, state)
        changing = [c for c in self.calls()[calls:] if c[0] not in ("is-enabled", "is-active")]
        self.assertEqual(changing, [])
        return result


def wait_until(predicate, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False
