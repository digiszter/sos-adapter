"""The release is derived from the release inputs (tools/release.py, README.md "Releases"): a scratch git repository and
a fake GitHub on the loopback with immutable published releases. What releases and what does not, the version from the
Conventional Commits, two quick merges, a stopped run and its re-run, and a published version that is never replaced."""

import contextlib
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse

from fakes import REPO, Key

sys.path.insert(0, os.path.join(REPO, "tools"))
import release  # noqa: E402

REPOSITORY = "owner/sos-adapter"


class FakeGitHub:
    """GitHub's release, tag and Actions API for one repository; a published release, its assets and tag never
    change (as with immutable releases); publishing a draft creates its tag on target_commitish."""

    def __init__(self):
        self.releases, self.tags, self.green, self.blobs = [], {}, set(), {}
        self.uploads, self.break_upload, self.no_digests = 0, None, False
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                server.route(self, "GET")

            def do_POST(self):
                server.route(self, "POST")

            def do_PATCH(self):
                server.route(self, "PATCH")

            def do_DELETE(self):
                server.route(self, "DELETE")

            def reply(self, code, body=None, kind="application/json", location=None):
                data = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b""
                self.send_response(code)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def find(self, release_id):
        return next((r for r in self.releases if r["id"] == release_id), None)

    def published(self, tag):
        return next((r for r in self.releases if r["tag_name"] == tag and not r["draft"]), None)

    def route(self, h, method):
        url = urllib.parse.urlsplit(h.path)
        path, query = url.path, dict(urllib.parse.parse_qsl(url.query))
        body = h.rfile.read(int(h.headers.get("Content-Length") or 0))
        repo = "/repos/" + REPOSITORY
        match = re.match(r"^/download/([0-9]+)$", path)
        if method == "GET" and match:
            return h.reply(200, self.blobs[int(match.group(1))], "application/octet-stream")
        if h.headers.get("Authorization") != "Bearer test-token":
            return h.reply(401, {"message": "Bad credentials"})
        if method == "GET" and path == repo + "/releases":
            return h.reply(200, self.releases if query.get("page", "1") == "1" else [])
        match = re.match(r"^%s/releases/tags/(.+)$" % repo, path)
        if method == "GET" and match:
            item = self.published(match.group(1))
            return h.reply(200, item) if item else h.reply(404, {"message": "Not Found"})
        match = re.match(r"^%s/releases/assets/([0-9]+)$" % repo, path)
        if method == "GET" and match:
            return h.reply(302, b"", location="%s/download/%s" % (self.url, match.group(1)))
        match = re.match(r"^%s/releases/([0-9]+)$" % repo, path)
        item = self.find(int(match.group(1))) if match else None
        if match and item is None:
            return h.reply(404, {"message": "Not Found"})
        if method == "GET" and item:
            return h.reply(200, item)
        if method in ("PATCH", "DELETE") and item and not item["draft"]:
            return h.reply(422, {"message": "Cannot modify an immutable release"})
        if method == "DELETE" and item:
            self.releases.remove(item)
            return h.reply(204)
        if method == "PATCH" and item:
            data = json.loads(body.decode())
            if data.get("draft") is False:
                if self.published(item["tag_name"]):
                    return h.reply(422, {"message": "already_exists"})
                self.tags.setdefault(item["tag_name"], data.get("target_commitish") or item["target_commitish"])
                item["draft"], item["immutable"] = False, True
            return h.reply(200, item)
        if method == "POST" and path == repo + "/releases":
            data = json.loads(body.decode())
            if self.published(data["tag_name"]):
                return h.reply(422, {"message": "already_exists"})
            new_id = max([r["id"] for r in self.releases] + [0]) + 1
            self.releases.append({"id": new_id, "tag_name": data["tag_name"], "draft": bool(data.get("draft")),
                                  "target_commitish": data["target_commitish"], "name": data.get("name"),
                                  "body": data.get("body"), "immutable": False, "assets": [],
                                  "upload_url": "%s/uploads%s/releases/%d/assets{?name,label}"
                                                % (self.url, repo, new_id)})
            return h.reply(201, self.releases[-1])
        match = re.match(r"^/uploads%s/releases/([0-9]+)/assets$" % repo, path)
        if method == "POST" and match:
            item = self.find(int(match.group(1)))
            if item is None or not item["draft"]:
                return h.reply(422, {"message": "Cannot upload to an immutable release"})
            self.uploads += 1
            if self.uploads == self.break_upload:
                return h.reply(502, {"message": "the upload broke off"})
            return h.reply(201, self.add_asset(item, query["name"], body))
        match = re.match(r"^%s/git/ref/tags/(.+)$" % repo, path)
        if method == "GET" and match:
            sha = self.tags.get(match.group(1))
            return h.reply(200, {"object": {"type": "commit", "sha": sha}}) if sha else h.reply(404, {})
        if method == "GET" and path == repo + "/actions/workflows/ci.yml/runs":
            ok = query.get("event") == "push" and query.get("status") == "success" and query["head_sha"] in self.green
            return h.reply(200, {"total_count": int(ok), "workflow_runs": []})
        return h.reply(404, {"message": "Not Found"})

    def add_asset(self, item, name, data):
        asset_id = len(self.blobs) + 1
        self.blobs[asset_id] = data
        asset = {"id": asset_id, "name": name, "state": "uploaded",
                 "digest": None if self.no_digests else "sha256:" + hashlib.sha256(data).hexdigest()}
        item["assets"].append(asset)
        return asset

    def seed(self, tag, sha, directory):
        """A published release of directory's files, as a former run left it."""
        new_id = max([r["id"] for r in self.releases] + [0]) + 1
        item = {"id": new_id, "tag_name": tag, "draft": False, "target_commitish": sha, "immutable": True,
                "assets": [], "upload_url": ""}
        self.releases.append(item)
        for name in sorted(os.listdir(directory)):
            with open(os.path.join(directory, name), "rb") as handle:
                self.add_asset(item, name, handle.read())
        self.tags[tag] = sha


# release.py runs in release.yml on the runner's Python only: CI's job on the hosts' oldest Python needs no second run.
@unittest.skipIf(sys.version_info < (3, 9), "release.py runs on the runner's current Python only")
class Release(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.mkdtemp(prefix="sos-adapter-release-keys-")
        cls.key = Key(cls.keys, "release@sos-adapter")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.keys)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sos-adapter-release-")
        self.repo = os.path.join(self.tmp, "repo")
        self.github = FakeGitHub()
        self.addCleanup(self.github.close)
        self.addCleanup(shutil.rmtree, self.tmp)
        saved = (release.HERE, dict(os.environ))
        self.addCleanup(self.restore, saved)
        release.HERE = self.repo
        os.environ.update(GITHUB_API_URL=self.github.url, GITHUB_REPOSITORY=REPOSITORY, GH_TOKEN="test-token",
                          GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "main")
        self.write({"sos-adapter": '#!/usr/bin/env python3\nVERSION = "0.0.0"\nprint("sos-adapter")\n',
                    "LICENSE": "licence\n", "schemas/adapter-v1.schema.json": "{}\n", "tools/dist.py": "# dist\n",
                    "README.md": "# sos-adapter\n", "requirements-ci.txt": "PyYAML==6.0.3\n",
                    ".github/workflows/ci.yml": "name: ci\n", "tests/test_x.py": "\n",
                    "allowed_signers": self.key.allowed()})
        self.first = self.commit("feat: add the sos-adapter CLI")
        self.github.seed("v0.1.0", self.first, self.dist("0.1.0", self.first))

    @staticmethod
    def restore(saved):
        release.HERE = saved[0]
        os.environ.clear()
        os.environ.update(saved[1])

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false"] + list(args),
                              check=True, stdout=subprocess.PIPE).stdout.decode().strip()

    def write(self, files):
        for rel, content in files.items():
            path = os.path.join(self.repo, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write(content)

    def commit(self, subject, files=None, green=True):
        self.write(files or {})
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", subject)
        sha = self.git("rev-parse", "HEAD")
        if green:
            self.github.green.add(sha)
        return sha

    def edit(self, rel, old, new):
        with open(os.path.join(self.repo, rel)) as handle:
            return {rel: handle.read().replace(old, new)}

    def dist(self, version, sha, extra=b""):
        """A signed package directory as the build makes it (the archive's bytes name the version and the commit)."""
        out = tempfile.mkdtemp(prefix="dist-", dir=self.tmp)
        archive = "sos-adapter-%s.tar.gz" % version
        data = ("sos-adapter %s %s" % (version, sha)).encode() + extra
        with open(os.path.join(out, archive), "wb") as handle:
            handle.write(data)
        with open(os.path.join(out, "SHA256SUMS"), "w") as handle:
            handle.write("%s  %s\n" % (hashlib.sha256(data).hexdigest(), archive))
        self.key.sign(out)
        return out

    def plan(self, *args):
        """release.py plan as the workflows run it: (exit code, output, key=values, notes)."""
        output, notes = os.path.join(self.tmp, "output"), os.path.join(self.tmp, "notes.md")
        for path in (output, notes):
            if os.path.exists(path):
                os.remove(path)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = release.main(["plan"] + list(args) + ["--output", output, "--notes", notes])
        with open(output) as handle:
            values = dict(line.split("=", 1) for line in handle.read().splitlines())
        text = ""
        if os.path.exists(notes):
            with open(notes) as handle:
                text = handle.read()
        return code, out.getvalue() + err.getvalue(), values, text

    def run_release(self):
        """release.yml's steps: plan --main, then build, publish and verify; the plan's key=values."""
        code, out, values, notes = self.plan("--main")
        self.assertEqual(code, 0, out)
        if values["release"] == "yes":
            notes_path = os.path.join(self.tmp, "notes-%s.md" % values["version"])
            with open(notes_path, "w") as handle:
                handle.write(notes)
            self.assertEqual(self.cli("publish", self.dist(values["version"], values["sha"]), values["version"],
                                      values["sha"], notes_path), 0)
        if values["version"]:
            self.assertEqual(self.cli("verify", values["version"]), 0)
        return values

    def cli(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = release.main(list(argv))
        self.last_error = err.getvalue()
        return code

    def published(self):
        return {r["tag_name"]: (self.github.tags.get(r["tag_name"]), sorted(a["digest"] for a in r["assets"]))
                for r in self.github.releases if not r["draft"]}

    # --- what releases ------------------------------------------------------------------------------------------------

    def test_a_change_of_the_script_releases_without_a_version_or_changelog_edit(self):
        sha = self.commit("fix: refuse an empty window", self.edit("sos-adapter", "print(", "print('fixed', "))
        values = self.run_release()
        self.assertEqual((values["release"], values["version"], values["sha"]), ("yes", "0.1.1", sha))
        self.assertEqual(self.github.tags["0.1.1"], sha)
        item = self.github.published("0.1.1")
        self.assertTrue(item["immutable"])
        self.assertIn("- fix: refuse an empty window (%s)" % sha[:12], item["body"])
        self.assertIn(release.inputs_digest(sha), item["body"])
        self.assertEqual(self.run_release()["release"], "no", "the next run finds it released")

    def test_documentation_tests_ci_and_ci_dependencies_release_nothing(self):
        for subject, files in (("docs: explain the windows", {"README.md": "# more\n"}),
                               ("test: cover the window", {"tests/test_x.py": "# more\n"}),
                               ("ci: pin the runner", {".github/workflows/ci.yml": "name: ci\non: push\n"}),
                               ("chore(deps): update PyYAML to 6.0.4", {"requirements-ci.txt": "PyYAML==6.0.4\n"}),
                               ("chore: a hand-written version", self.edit("sos-adapter", '"0.0.0"', '"9.9.9"'))):
            sha = self.commit(subject, files)
            code, out, values, notes = self.plan()
            self.assertEqual((code, values["release"], values["version"], notes), (0, "no", "0.1.0", ""), subject)
            self.assertIn("the release inputs are the same as v0.1.0's", out)
            self.assertEqual(self.run_release()["release"], "no", subject)
        self.assertEqual(list(self.published()), ["v0.1.0"])
        self.assertEqual(self.git("rev-parse", "HEAD"), sha)

    def test_every_release_input_releases(self):
        for rel in ("LICENSE", "schemas/adapter-v1.schema.json", "tools/dist.py", "schemas/deployment-v1.schema.json"):
            self.commit("fix: change %s" % rel, {rel: "changed %s\n" % rel})
            self.assertEqual(self.plan()[2]["release"], "yes", rel)
            self.git("reset", "-q", "--hard", self.first)

    def test_the_version_follows_the_conventional_commits_and_a_breaking_change_leaves_0x(self):
        for subjects, version in ((["fix: a", "docs: b"], "0.1.1"), (["fix: a", "feat(auto): b"], "0.2.0"),
                                  (["feat!: drop the v0 manifest"], "1.0.0"), (["refactor: x"], "0.1.1"),
                                  (["fix: a\n\nBREAKING CHANGE: the state moved"], "1.0.0"),
                                  (["perf(units)!: one pass"], "1.0.0")):
            for n, subject in enumerate(subjects):
                self.commit(subject, {"sos-adapter": '#!/usr/bin/env python3\nVERSION = "0.0.0"\n# %s %d\n'
                                      % (version, n)})
            code, _, values, notes = self.plan()
            self.assertEqual((code, values["version"]), (0, version), subjects)
            self.assertTrue(notes.startswith("## %s\n" % version))
            self.git("reset", "-q", "--hard", self.first)

    def test_a_merge_counts_by_its_own_change_and_its_branch_by_its_commits(self):
        # A pull request merged with a merge commit: its commits make the version, the merge itself changes nothing.
        self.git("checkout", "-q", "-b", "pr")
        fix = self.commit("fix: a", self.edit("sos-adapter", "print(", "print(1, "))
        self.git("checkout", "-q", "main")
        self.commit("docs: b", {"README.md": "# b\n"})
        self.git("merge", "-q", "--no-ff", "pr", "-m", "Merge pull request #1 from owner/pr")
        code, _, values, notes = self.plan()
        self.assertEqual((code, values["version"]), (0, "0.1.1"))
        self.assertIn("- fix: a (%s)" % fix[:12], notes)
        self.assertNotIn("Merge pull request", notes)
        # A merge that changes a release input itself counts by its own subject: here a breaking change.
        self.git("checkout", "-q", "-b", "docs")
        self.commit("docs: c", {"README.md": "# c\n"})
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-commit", "docs")
        self.write(self.edit("sos-adapter", "print(", "print(2, "))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "feat!: drop the old manifest")
        merge = self.git("rev-parse", "HEAD")
        code, _, values, notes = self.plan()
        self.assertEqual((code, values["version"]), (0, "1.0.0"))
        self.assertIn("- feat!: drop the old manifest (%s)" % merge[:12], notes)
        self.assertNotIn("docs: c", notes)

    def test_a_pull_request_needs_conventional_subjects_where_it_changes_a_release_input(self):
        self.commit("Update the README", {"README.md": "# x\n"})
        self.assertEqual(self.plan()[0], 0, "a documentation commit needs no type")
        sha = self.commit("Update sos-adapter", self.edit("sos-adapter", "print(", "print(1, "))
        code, out, _, _ = self.plan()
        self.assertEqual(code, 1)
        self.assertIn("::error::%s Update sos-adapter: not a Conventional Commits subject" % sha[:12], out)
        # Merged anyway: main releases the changed package as a patch and warns.
        code, out, values, _ = self.plan("--main")
        self.assertEqual((code, values["release"], values["version"]), (0, "yes", "0.1.1"))
        self.assertIn("::warning::", out)

    # --- main: two quick merges, a stopped run, a published version ---------------------------------------------------

    def test_two_quick_merges_lose_nothing(self):
        # The second push cancels the first one's CI (ci.yml's concurrency): one release has both.
        first = self.commit("fix: a", self.edit("sos-adapter", "print(", "print(1, "), green=False)
        second = self.commit("feat: b", self.edit("LICENSE", "licence", "licence b"))
        values = self.run_release()
        self.assertEqual((values["version"], values["sha"]), ("0.2.0", second))
        body = self.github.published("0.2.0")["body"]
        self.assertIn("fix: a (%s)" % first[:12], body)
        self.assertIn("feat: b (%s)" % second[:12], body)
        # A run that waited, and a re-run of the first push's run: nothing more to release, nothing replaced.
        self.assertEqual(self.run_release()["release"], "no")
        self.git("checkout", "-q", "--detach", first)
        self.assertIn("is contained in 0.2.0", self.plan()[1])
        self.git("checkout", "-q", "main")
        self.assertEqual(sorted(self.published()), ["0.2.0", "v0.1.0"])

    def test_a_merge_whose_ci_is_still_running_is_released_by_the_next_run(self):
        first = self.commit("fix: a", self.edit("sos-adapter", "print(", "print(1, "))
        second = self.commit("fix: b", self.edit("sos-adapter", "print(", "print(2, "), green=False)
        self.assertEqual((self.run_release()["sha"], self.published()["0.1.1"][0]), (first, first))
        self.github.green.add(second)
        self.assertEqual(self.run_release()["version"], "0.1.2")
        self.assertEqual(self.published()["0.1.2"][0], second)

    def test_a_red_main_releases_nothing_until_it_is_green(self):
        self.commit("fix: a", self.edit("sos-adapter", "print(", "print(1, "), green=False)
        code, out, values, _ = self.plan("--main")
        self.assertEqual((code, values["release"], values["version"]), (0, "no", "0.1.0"))
        self.assertIn("no commit after v0.1.0 has a successful CI run", out)

    def test_a_stopped_run_is_completed_by_a_rerun(self):
        sha = self.commit("fix: a", self.edit("sos-adapter", "print(", "print(1, "))
        _, _, values, notes = self.plan("--main")
        notes_path = os.path.join(self.tmp, "notes.txt")
        with open(notes_path, "w") as handle:
            handle.write(notes)
        # The run stops in the middle of the uploads: a draft with one asset, no tag, nothing published.
        self.github.uploads, self.github.break_upload = 0, 2
        built = self.dist("0.1.1", sha)
        self.assertEqual(self.cli("publish", built, "0.1.1", sha, notes_path), 1)
        self.assertIn("the upload broke off", self.last_error)
        self.assertEqual([(r["draft"], len(r["assets"])) for r in self.github.releases if r["tag_name"] == "0.1.1"],
                         [(True, 1)])
        self.assertNotIn("0.1.1", self.github.tags)
        # A draft of another version that an older run left behind goes too.
        self.github.releases.append({"id": 99, "tag_name": "v0.2.0", "draft": True, "assets": []})
        self.assertEqual(self.run_release()["version"], "0.1.1")
        self.assertEqual([(r["tag_name"], r["draft"], len(r["assets"])) for r in self.github.releases],
                         [("v0.1.0", False, 3), ("0.1.1", False, 3)])
        # Stopped after publishing, before the check: the re-run finds nothing to release and checks it.
        self.assertEqual(self.cli("publish", built, "0.1.1", sha, notes_path), 0, "the same content again")
        self.assertEqual(self.run_release()["release"], "no")

    def test_uploads_without_a_digest_from_github_are_checked_by_their_download(self):
        self.github.no_digests = True
        sha = self.commit("fix: a", self.edit("sos-adapter", "print(", "print(1, "))
        self.assertEqual(self.run_release()["version"], "0.1.1")
        self.assertEqual(self.github.tags["0.1.1"], sha)

    def test_a_published_version_tag_or_package_is_never_replaced(self):
        sha = self.commit("fix: a", self.edit("sos-adapter", "print(", "print(1, "))
        self.run_release()
        before = self.published()
        other = self.dist("0.1.1", sha, extra=b" other bytes")
        notes = os.path.join(self.tmp, "n.md")
        with open(notes, "w") as handle:
            handle.write("## 0.1.1\n")
        self.assertEqual(self.cli("publish", other, "0.1.1", sha, notes), 1)
        self.assertIn("0.1.1 is published with other content: a published version is never replaced", self.last_error)
        later = self.commit("fix: b", self.edit("sos-adapter", "print(", "print(2, "))
        self.assertEqual(self.cli("publish", self.dist("0.1.1", later), "0.1.1", later, notes), 1)
        self.assertEqual(self.published(), before)
        # A tag of the next version made by hand elsewhere, in either form: refused, not moved, nothing published.
        self.github.tags["0.1.2"] = self.first
        self.assertEqual(self.cli("publish", self.dist("0.1.2", later), "0.1.2", later, notes), 1)
        self.assertIn("the tag 0.1.2 points to %s, not to %s" % (self.first, later), self.last_error)
        del self.github.tags["0.1.2"]
        self.github.tags["v0.1.2"] = later
        self.assertEqual(self.cli("publish", self.dist("0.1.2", later), "0.1.2", later, notes), 1)
        self.assertIn("the tag v0.1.2 exists: a version is never reused", self.last_error)
        self.assertEqual(self.github.published("0.1.2"), None)
        # A version released as the earlier releases are tagged, with v, is never released again without it.
        self.assertEqual(self.cli("publish", self.dist("0.1.0", later), "0.1.0", later, notes), 1)
        self.assertIn("0.1.0 is published as v0.1.0: a version is never reused", self.last_error)
        self.assertEqual(self.published(), before)

    def test_verify_refuses_a_release_that_does_not_match_its_signed_sums(self):
        sha = self.commit("fix: a", self.edit("sos-adapter", "print(", "print(1, "))
        broken = self.dist("0.1.1", sha)
        with open(os.path.join(broken, "sos-adapter-0.1.1.tar.gz"), "ab") as handle:
            handle.write(b"changed after signing")
        self.github.seed("v0.1.1", sha, broken)
        self.assertEqual(self.cli("verify", "0.1.1"), 1)
        self.assertIn("SHA256SUMS does not list exactly the package's digest", self.last_error)
        os.remove(os.path.join(self.repo, "allowed_signers"))
        self.commit("chore: drop the trust anchor")
        self.github.seed("0.1.2", self.git("rev-parse", "HEAD"), self.dist("0.1.2", sha))
        self.assertEqual(self.cli("verify", "0.1.2"), 1)


if __name__ == "__main__":
    unittest.main()
