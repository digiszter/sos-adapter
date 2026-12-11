#!/usr/bin/env python3
"""sos-adapter's release, derived from its release inputs (README.md, "Releases").

    release.py plan [--main] [--output FILE] [--notes FILE]
        What a release would be: the last full published release L, whether the release inputs changed since L's
        commit, the commits that changed them and the next version they make. The target is HEAD; with --main, the
        newest commit of main's first-parent line whose push CI succeeded. A pull request's plan fails on a commit that
        changes a release input without a Conventional Commits subject. --output: key=value lines (release, version,
        sha, last); --notes: the release notes.
    release.py publish DIST VERSION SHA NOTES
        Publish DIST's package, SHA256SUMS and SHA256SUMS.sig as VERSION of commit SHA: a draft with the assets
        first, then the release, which creates the tag VERSION. Again on the same content: nothing to do.
    release.py verify VERSION
        Download VERSION's assets (the tag VERSION, or vVERSION of an earlier release) and check them: complete, the
        tag on the release's commit, the signature against that commit's allowed_signers, the digests.

Release inputs, the only paths that make a release: INPUTS (the script without its version line, the schemas, the
licence, the packaging). Documentation, tests, examples, CI and the CI's dependencies make none. Nothing here writes a
version or a changelog into the checkout: the build stamps the version into the package, and the notes are the
release's changelog.

Tags: a release is tagged X.Y.Z; the earlier releases keep their tags vX.Y.Z, which count the same (the last release,
a version that is never reused).

GitHub: GITHUB_API_URL, GITHUB_REPOSITORY, GH_TOKEN (or GITHUB_TOKEN). Standard library only; it runs on the runner's
Python (release.yml, the pull request's check).
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
INPUTS = ("sos-adapter", "schemas", "LICENSE", "tools/dist.py")
VERSION_LINE = re.compile(rb'(?m)^VERSION = "[^"\n]*"$')
SUBJECT = re.compile(r"^(?P<type>[a-z]+)(?:\([^()\n]*\))?(?P<bang>!)?: \S")
TYPES = ("feat", "fix", "perf", "refactor", "revert", "build", "chore", "ci", "docs", "style", "test")
BUMPS = ("patch", "minor", "major")
CI_WORKFLOW = "ci.yml"
TAG = re.compile(r"^v?([0-9]+)\.([0-9]+)\.([0-9]+)$")


class Failed(Exception):
    pass


# --- git --------------------------------------------------------------------------------------------------------------

def git(*args, data=False):
    out = subprocess.run(["git", "-C", HERE] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if out.returncode != 0:
        raise Failed("git %s: %s" % (" ".join(args), out.stderr.decode(errors="replace").strip()))
    return out.stdout if data else out.stdout.decode()


def is_ancestor(old, new):
    return subprocess.run(["git", "-C", HERE, "merge-base", "--is-ancestor", old, new]).returncode == 0


def inputs_digest(ref):
    """sha256 over every release input of ref: mode, path, content; the script's VERSION line is not one."""
    entries = [line.split("\t", 1) for line in git("ls-tree", "-r", "--full-tree", ref, "--", *INPUTS).splitlines()]
    blobs = subprocess.run(["git", "-C", HERE, "cat-file", "--batch"], stdout=subprocess.PIPE, check=True,
                           input="".join(meta.split()[2] + "\n" for meta, _ in entries).encode()).stdout
    lines = []
    for meta, path in entries:
        header, blobs = blobs.split(b"\n", 1)
        size = int(header.split()[2])
        content, blobs = blobs[:size], blobs[size + 1:]
        if path == "sos-adapter":
            content = VERSION_LINE.sub(b'VERSION = "0.0.0"', content)
        lines.append("%s %s %s\n" % (meta.split()[0], hashlib.sha256(content).hexdigest(), path))
    return "sha256:" + hashlib.sha256("".join(lines).encode()).hexdigest()


def commits(base, ref):
    """The commits after base up to ref that change a release input themselves, oldest first: (sha, subject, body).
    A merge counts where its result differs from every parent's: a change made in the merge itself."""
    span = ref if base is None else "%s..%s" % (base, ref)
    out = []
    for item in git("log", "--reverse", "--topo-order", "--format=%H%x00%P%x00%s%x00%b%x1e", span).split("\x1e"):
        if not item.strip():
            continue
        sha, parents, subject, body = item.strip("\n").split("\0", 3)
        kind = "--cc" if len(parents.split()) > 1 else "--root"
        if git("diff-tree", "-r", "--no-commit-id", "--name-only", kind, sha, "--", *INPUTS).strip():
            out.append((sha, subject, body))
    return out


def bump_of(subject, body):
    """The Conventional Commits bump of one commit: major, minor, patch; None if the subject is not one."""
    match = SUBJECT.match(subject)
    if not match or match.group("type") not in TYPES:
        return None
    if match.group("bang") or re.search(r"(?m)^BREAKING[ -]CHANGE: ", body):
        return "major"
    return "minor" if match.group("type") == "feat" else "patch"


def next_version(last, bump):
    """The same rule from 0.x on: a breaking change makes the next major (0.x to 1.0.0), as an adapter's
    compatibility.cli.below of 1.0.0 counts the whole 0.x line compatible."""
    major, minor, patch = last
    if bump == "major":
        return (major + 1, 0, 0)
    if bump == "minor":
        return (major, minor + 1, 0)
    return (major, minor, patch + 1)


def text(version):
    return "%d.%d.%d" % version


# --- GitHub -----------------------------------------------------------------------------------------------------------

def api_url(path):
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    return base + "/repos/" + os.environ.get("GITHUB_REPOSITORY", "digiszter/sos-adapter") + path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def request(method, url, body=None, kind="application/json", accept="application/vnd.github+json", ok=(200,)):
    """(status, bytes); a status outside ok fails. A redirect is followed without the token (an asset's storage)."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    headers = {"Accept": accept, "User-Agent": "sos-adapter-release", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = kind
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
    try:
        with OPENER.open(urllib.request.Request(url, data=body, method=method, headers=headers), timeout=60) as resp:
            code, data = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        code, data = exc.code, exc.read()
        if code in (301, 302, 307) and exc.headers.get("Location"):
            plain = urllib.request.Request(exc.headers["Location"], headers={"User-Agent": "sos-adapter-release"})
            with urllib.request.urlopen(plain, timeout=60) as resp:
                code, data = resp.status, resp.read()
    except urllib.error.URLError as exc:
        raise Failed("%s %s: %s" % (method, url, exc.reason))
    if code not in ok:
        raise Failed("%s %s: HTTP %d %s" % (method, url, code, data[:300].decode(errors="replace")))
    return code, data


def api(method, path, body=None, ok=(200,)):
    code, data = request(method, api_url(path), body, ok=ok)
    return code, (json.loads(data.decode()) if data.strip() else None)


def releases():
    """Every release of the repository (drafts too, for a token that may write)."""
    out, page = [], 1
    while True:
        _, batch = api("GET", "/releases?per_page=100&page=%d" % page)
        out.extend(batch)
        if len(batch) < 100:
            return out
        page += 1


def tag_commit(tag):
    """The commit a tag points to, None without the tag."""
    code, ref = api("GET", "/git/ref/tags/" + tag, ok=(200, 404))
    if code == 404:
        return None
    obj = ref["object"]
    while obj["type"] == "tag":
        _, tag_obj = api("GET", "/git/tags/" + obj["sha"])
        obj = tag_obj["object"]
    return obj["sha"]


def tags_of(version):
    """The tags of a version: X.Y.Z, and vX.Y.Z as the earlier releases are tagged."""
    return (version, "v" + version)


def asset_names(version):
    return sorted(("sos-adapter-%s.tar.gz" % version, "SHA256SUMS", "SHA256SUMS.sig"))


def last_release():
    """The highest published release X.Y.Z or vX.Y.Z: (version, commit, tag), or None. An incomplete one fails: it is
    published and cannot be repaired, so the next release must not build on it unnoticed."""
    published = []
    for item in releases():
        match = TAG.match(item.get("tag_name") or "")
        if match and not item.get("draft"):
            published.append((tuple(int(g) for g in match.groups()), item))
    if not published:
        return None
    version, item = max(published, key=lambda pair: pair[0])
    names = sorted(a["name"] for a in item.get("assets", []) if a.get("state", "uploaded") == "uploaded")
    if names != asset_names(text(version)):
        raise Failed("%s is published but incomplete (%s): a person decides" % (item["tag_name"], ", ".join(names)))
    commit = tag_commit(item["tag_name"])
    if commit is None:
        raise Failed("%s is published without its tag" % item["tag_name"])
    return version, commit, item["tag_name"]


def ci_succeeded(sha):
    query = urllib.parse.urlencode({"head_sha": sha, "event": "push", "status": "success", "per_page": 1})
    _, data = api("GET", "/actions/workflows/%s/runs?%s" % (CI_WORKFLOW, query))
    return data.get("total_count", 0) > 0


# --- plan -------------------------------------------------------------------------------------------------------------

def plan(main=False):
    """The release plan as a dict: release (bool), version, sha, last, inputs, commits, problems, reason."""
    last = last_release()
    base = last[1] if last else None
    head = git("rev-parse", "HEAD").strip()
    out = {"release": False, "last": text(last[0]) if last else None, "sha": head, "commits": [], "problems": []}
    tag = last[2] if last else None
    if base and subprocess.run(["git", "-C", HERE, "cat-file", "-e", base + "^{commit}"],
                               stderr=subprocess.DEVNULL).returncode != 0:
        raise Failed("%s's commit %s is not in this clone (fetch-depth: 0)" % (tag, base))
    if main:
        # Main's newest commit whose push CI passed: a run that started for an older commit releases everything
        # that is green by now, so a run GitHub cancels while it waits loses nothing.
        span = head if base is None else "%s..%s" % (base, head)
        line = git("rev-list", "--first-parent", "--max-count=100", span).split()
        green = next((sha for sha in line if ci_succeeded(sha)), None)
        if green is None:
            out["reason"] = "no commit after %s has a successful CI run" % tag if line else \
                "main is %s's commit" % tag
            out["version"] = out["last"]
            return out
        out["sha"] = green
    target = out["sha"]
    if base and not is_ancestor(base, target):
        if is_ancestor(target, base):
            out["reason"] = "%s is contained in %s" % (target[:12], tag)
            out["version"] = out["last"]
            return out
        raise Failed("%s is not a descendant of %s's commit %s" % (target, tag, base))
    out["inputs"] = inputs_digest(target)
    if base and inputs_digest(base) == out["inputs"]:
        out["reason"] = "the release inputs are the same as %s's" % tag
        out["version"] = out["last"]
        return out
    level = -1
    for sha, subject, body in commits(base, target):
        bump = bump_of(subject, body)
        if bump is None:
            out["problems"].append("%s %s: not a Conventional Commits subject (type: %s)"
                                   % (sha[:12], subject, ", ".join(TYPES)))
            bump = "patch"
        level = max(level, BUMPS.index(bump))
        out["commits"].append((sha, subject, bump))
    if level < 0:
        out["problems"].append("the release inputs changed, but no commit after %s changes them itself"
                               % (tag or "the start"))
    bump = BUMPS[max(level, 0)]
    out.update(release=True, bump=bump, version=text(next_version(last[0] if last else (0, 0, 0), bump)),
               reason="the release inputs changed since %s" % (tag or "the start"))
    return out


def notes(result):
    lines = ["## %s" % result["version"], ""]
    lines += ["- %s (%s)" % (subject, sha[:12]) for sha, subject, _ in result["commits"]]
    lines += ["", "Release inputs (%s): %s at %s." % (", ".join(INPUTS), result["inputs"], result["sha"]),
              "", 'Verify before installing: README.md, "Releases".', ""]
    return "\n".join(lines)


def summary(result):
    if not result["release"]:
        return "No release: %s (last release: %s, %s)." % (result["reason"], result["last"], result["sha"][:12])
    lines = ["Release %s (%s bump; last release: %s): %s." % (result["version"], result["bump"], result["last"],
                                                               result["reason"]), ""]
    lines += ["- %s: %s" % (bump, subject) for _, subject, bump in result["commits"]]
    return "\n".join(lines)


# --- publish and verify -----------------------------------------------------------------------------------------------

def sha256(path):
    with open(path, "rb") as handle:
        return "sha256:" + hashlib.sha256(handle.read()).hexdigest()


def local_assets(dist, version):
    out = {}
    for name in asset_names(version):
        path = os.path.join(dist, name)
        if not os.path.isfile(path):
            raise Failed("%s is missing" % path)
        out[name] = path
    return out


def asset_digest(asset):
    """GitHub's digest of an asset, or the digest of its download where GitHub has none (yet)."""
    if asset.get("digest"):
        return asset["digest"]
    _, data = request("GET", api_url("/releases/assets/%d" % asset["id"]), accept="application/octet-stream")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def same_assets(release, files):
    have = {a["name"]: a for a in release.get("assets", []) if a.get("state", "uploaded") == "uploaded"}
    if sorted(have) != sorted(files):
        return False
    return all(asset_digest(have[name]) == sha256(path) for name, path in files.items())


def publish(dist, version, sha, notes_path):
    tag = version
    files = local_assets(dist, version)
    with open(notes_path) as handle:
        body = handle.read()
    for item in releases():
        if item.get("draft") and TAG.match(item.get("tag_name") or ""):
            # A draft is a run's that stopped before publishing (runs of release.yml wait for each other).
            api("DELETE", "/releases/%d" % item["id"], ok=(204,))
            print("deleted the unpublished draft %s (id %d)" % (item["tag_name"], item["id"]))
            continue
        if item.get("tag_name") == "v" + version:
            raise Failed("%s is published as v%s: a version is never reused" % (version, version))
        if item.get("tag_name") == tag:
            # Published releases are never changed: the same content again is done, any other is refused.
            if tag_commit(tag) == sha and same_assets(item, files):
                print("%s is published with this content already" % tag)
                return
            raise Failed("%s is published with other content: a published version is never replaced" % tag)
    existing = tag_commit(tag)
    if existing not in (None, sha):
        raise Failed("the tag %s points to %s, not to %s: a version is never reused" % (tag, existing, sha))
    if tag_commit("v" + version) is not None:
        raise Failed("the tag v%s exists: a version is never reused" % version)
    _, draft = api("POST", "/releases", {"tag_name": tag, "target_commitish": sha, "name": "sos-adapter " + version,
                                         "body": body, "draft": True}, ok=(201,))
    upload = draft["upload_url"].split("{", 1)[0]
    for name, path in files.items():
        with open(path, "rb") as handle:
            request("POST", upload + "?" + urllib.parse.urlencode({"name": name}), handle.read(),
                    kind="application/octet-stream", ok=(201,))
    _, draft = api("GET", "/releases/%d" % draft["id"])
    if not same_assets(draft, files):
        raise Failed("the draft %s's assets differ from the build: not published" % tag)
    # Publishing creates the tag on sha: before this, the run leaves at most a draft behind.
    _, done = api("PATCH", "/releases/%d" % draft["id"], {"draft": False, "tag_name": tag, "target_commitish": sha})
    print("published %s on %s: %s" % (tag, sha, done.get("html_url", "")))


def verify(version):
    for tag in tags_of(version):
        code, item = api("GET", "/releases/tags/" + tag, ok=(200, 404))
        if code == 200:
            break
    else:
        raise Failed("no release of %s (tag %s)" % (version, " or ".join(tags_of(version))))
    names = sorted(a["name"] for a in item.get("assets", []))
    if item.get("draft") or names != asset_names(version):
        raise Failed("%s is not a complete published release: %s" % (tag, ", ".join(names)))
    commit = tag_commit(tag)
    for _ in range(5):
        if commit:
            break
        time.sleep(3)                       # the tag a publish has just created may show a moment later
        commit = tag_commit(tag)
    if commit is None:
        raise Failed("%s is published without its tag" % tag)
    with tempfile.TemporaryDirectory() as tmp:
        for asset in item["assets"]:
            _, data = request("GET", api_url("/releases/assets/%d" % asset["id"]), accept="application/octet-stream")
            path = os.path.join(tmp, asset["name"])
            with open(path, "wb") as handle:
                handle.write(data)
            if asset.get("digest") and asset["digest"] != sha256(path):
                raise Failed("%s: %s differs from GitHub's digest" % (tag, asset["name"]))
        signers = os.path.join(tmp, "allowed_signers")
        with open(signers, "wb") as handle:
            handle.write(git("cat-file", "blob", "%s:allowed_signers" % commit, data=True))
        with open(os.path.join(tmp, "SHA256SUMS"), "rb") as sums:
            check = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", signers, "-I", "release@sos-adapter",
                                    "-n", "file", "-s", os.path.join(tmp, "SHA256SUMS.sig")], stdin=sums,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if check.returncode != 0:
            raise Failed("%s: the signature of SHA256SUMS: %s" % (tag, check.stdout.decode(errors="replace").strip()))
        with open(os.path.join(tmp, "SHA256SUMS")) as handle:
            listed = dict(reversed(line.split(None, 1)) for line in handle.read().splitlines() if line.strip())
        archive = "sos-adapter-%s.tar.gz" % version
        if listed != {archive: sha256(os.path.join(tmp, archive))[len("sha256:"):]}:
            raise Failed("%s: SHA256SUMS does not list exactly the package's digest" % tag)
    print("%s verified: %s, the signature of SHA256SUMS, %s; immutable: %s"
          % (tag, commit, archive, item.get("immutable", "unknown")))


def main(argv):
    try:
        if argv[:1] == ["plan"]:
            args, main_line, output, notes_path = argv[1:], False, None, None
            while args:
                if args[0] == "--main":
                    main_line, args = True, args[1:]
                elif args[0] in ("--output", "--notes") and len(args) > 1:
                    output, notes_path = (args[1], notes_path) if args[0] == "--output" else (output, args[1])
                    args = args[2:]
                else:
                    raise SystemExit(__doc__)
            result = plan(main_line)
            print(summary(result))
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as handle:
                    handle.write(summary(result) + "\n")
            for problem in result["problems"]:
                print(("::warning::" if main_line else "::error::") + problem)
            if output:
                with open(output, "a") as handle:
                    handle.write("release=%s\nversion=%s\nsha=%s\nlast=%s\n" % (
                        "yes" if result["release"] else "no", result["version"] or "", result["sha"],
                        result["last"] or ""))
            if notes_path and result["release"]:
                with open(notes_path, "w") as handle:
                    handle.write(notes(result))
            # A pull request fixes its subjects before the merge; main releases anyway (a changed input is a patch).
            return 1 if result["problems"] and not main_line else 0
        if argv[:1] == ["publish"] and len(argv) == 5:
            publish(*argv[1:])
            return 0
        if argv[:1] == ["verify"] and len(argv) == 2:
            verify(argv[1])
            return 0
    except Failed as exc:
        print("release.py: %s" % exc, file=sys.stderr)
        return 1
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
