# sos-adapter

The local operator CLI for School OS external adapters. An external adapter is a program on a host in the institution's
own network that collects data the School OS server cannot reach and pushes it to School OS over HTTPS. `sos-adapter`
installs, checks, updates and rolls back such adapters, the same way for every adapter: what an adapter needs comes
from its package manifest (`adapter.yaml`), what a host runs from the institution's deployment manifest
(`hosts/<host>.yaml`).

One Python 3.8+ file, standard library only; OpenSSH 8.2+ for signatures, systemd for units, git for automatic updates.
No daemon, no Docker, no central SSH. A release changes nothing; a merged pin is applied by the host's operator
(`update apply`), or, when the host's manifest says so, by the host itself in its update window ("Automatic updates").

## Commands

```text
sos-adapter list                              the CLI and every instance: pinned and installed versions
sos-adapter <instance> install                first install; once the settings are filled in, enables and starts it
sos-adapter <instance> status                 versions, units, settings file, an interrupted operation
sos-adapter <instance> logs [-n N] [-f]       the journal of the instance's units
sos-adapter <instance> validate               the installation against its package, its settings and the host
sos-adapter <instance> update check           read-only: is the pinned version installed (exit 0), pending (3)
sos-adapter <instance> update plan            read-only: download and verify the pinned release, show the steps
sos-adapter <instance> update apply           switch to the pinned version
sos-adapter <instance> rollback [VERSION] [--state-format N]
sos-adapter <instance> uninstall              removes the units and the program; settings and state stay
sos-adapter self install --host H --deployment FILE [--from DIR] [--api URL]
sos-adapter self status | update check | update plan | update apply | rollback
sos-adapter auto run                          pull the deployment clone, apply what changed (the timer runs it)
sos-adapter auto status [--json]              mode, window, timer, pending updates, the last runs
sos-adapter manifest validate FILE...
```

`--json` is available for the read-only commands. Read-only commands never change the installation; every changing
command takes the host lock (`/var/lib/sos-adapter/lock`).

## Concepts

- **Adapter type** (`adapter.yaml` → `adapter`): `<vendor>.<function>`, e.g. `example.counters`.
- **Instance id** (deployment manifest → `instances` key): local to the host, e.g. `counters`. Never hard-coded.
- **School OS binding** (deployment manifest → `binding`): `<function>/<binding instance>`, the School OS setting
  `adapters.<function>.<instance>` the instance sends to.

A host may run several instances of one type, each with its own binding.

## Files on the host

```text
/usr/local/sbin/sos-adapter                       → /opt/sos-adapter/cli/current/sos-adapter
/opt/sos-adapter/cli/releases/X.Y.Z/              the CLI, one directory per version (current, previous)
/opt/sos-adapter/adapters/<instance>/releases/X.Y.Z/   an adapter, one directory per version (current, previous)
/etc/systemd/system/sos-<instance>_<name>.*       the active version's units
/etc/sos-adapter/sos-adapter.conf                 host, deployment manifest path
/etc/sos-adapter/trust/<owner>__<repo>.allowed_signers   trust anchors, placed by the operator
/etc/sos-adapter/github-token                     read-only download token (root, 600), placed by the operator
/etc/sos-adapter/instances/<instance>/env         an instance's settings and secrets (root, 600)
/var/lib/sos-adapter-<instance>/                  an instance's persistent state (spool), systemd state directory
/var/lib/sos-adapter/instances/<instance>.json    what the CLI records about an instance
/var/lib/sos-adapter/auto.json                    the automatic update's last runs and failed pins
/etc/systemd/system/sos-adapter-update.{service,timer}   the CLI's own timer (sos-adapter auto run)
```

Settings, tokens and state are never deleted or overwritten by the CLI.

## Bootstrap

As root on a new host:

1. Clone the institution's deployment repository read-only (deploy key or read token), e.g. to `/srv/sos-deployment`.
   The host's `hosts/<host>.yaml` is added there by a pull request first.
2. Place the trust anchors from each repository's `allowed_signers` (never from a release) and compare the fingerprint:

   ```sh
   install -d -m 755 /etc/sos-adapter/trust
   install -m 644 allowed_signers /etc/sos-adapter/trust/<owner>__sos-adapter.allowed_signers
   awk '{print $3, $4}' /etc/sos-adapter/trust/<owner>__sos-adapter.allowed_signers | ssh-keygen -lf -
   ```

3. For private releases, a fine-grained token: only the repositories the host installs from, *Contents: Read-only*,
   with an expiry date:

   ```sh
   sh -c 'umask 077; cat > /etc/sos-adapter/github-token'
   ```

4. Download and verify the CLI release once by hand (see „Releases”), then let it install itself:

   ```sh
   tar xzf sos-adapter-X.Y.Z.tar.gz
   python3 sos-adapter-X.Y.Z/sos-adapter self install --host <host> --deployment /srv/sos-deployment/hosts/<host>.yaml
   sos-adapter list
   ```

   Offline: `--from DIR`, a directory with the three release files.

## Install and update

```sh
sos-adapter counters install
sudoedit /etc/sos-adapter/instances/counters/env
sos-adapter counters install          # settings complete: units enabled and started
sos-adapter counters validate
```

An update starts with a merged pull request in the deployment repository; on a host with manual updates:

```sh
git -C /srv/sos-deployment pull --ff-only
sos-adapter counters update plan
sos-adapter counters update apply
```

What `update apply` (and `install`) guarantees:

- The release is verified before anything changes: the SSH signature of `SHA256SUMS` against the local trust anchor,
  and the package against the pinned digest.
- The archive is unpacked defensively: one top directory, regular files only, no links or `..`, size limits, only the
  files `adapter.yaml` lists, never setuid.
- `adapter.yaml` is validated: schema version (unknown versions are refused), type and binding, CLI range, runtime,
  units, state format.
- No package script runs as root. Units are installed declaratively and must run under a systemd dynamic user. Unit
  files are read as systemd reads them and may use only an allowlist of keys and values (`UNIT_KEYS` in the script):
  units that could gain privileges, act on the host (a reboot or power-off action, a file opened as root) or start
  units outside the package are refused.
- The switch is controlled: timers stop first, a running collection may finish (`state.stop_timeout`), then services
  stop; units are restored to their previous enabled/running state afterwards.
- If the new version's units fail and the old version can read the state, the CLI rolls back automatically.

`rollback` switches to `previous` or a named installed version, only if that version reads the current state format.
The CLI updates itself the same way (`self update …`, `self rollback`), from its own repository and trust anchor; an
adapter package can never write to the CLI's directory.

## Automatic updates

A merged pull request of the deployment repository (Renovate merges its own once the check is green) is what the host
applies by itself, still pull-based and without a daemon. The host's manifest decides:

```yaml
updates:
  mode: automatic                        # manual (the default): only the operator runs update apply
  window: ["07:00-11:30", "13:00-20:30"] # the host's local time; an end before the start passes midnight
```

From 0.2.0 the CLI installs its own oneshot timer, `sos-adapter-update.timer` (every 15 minutes), when it is installed
or updated, and a rollback below 0.2.0 removes it. An update from a CLI before 0.2.0 is made by the old CLI, which does
not know the timer: run `sudo sos-adapter auto run` once afterwards, it installs and enables the timer. Each run of
`sos-adapter auto run`:

1. pulls the deployment clone, fast-forward only. The merged manifest is checked first; a clone with local changes, a
   history that is not a fast-forward or a manifest the CLI refuses: nothing is pulled, nothing changes;
2. in manual mode stops here (it lists what is pending);
3. in automatic mode, inside a window: downloads and checks every pending update first (the signature, the digest, the
   package, an instance's readable state); when one fails its check, none is applied and the run fails. Then
   `self update apply` if the CLI's pin differs (the rest of the run is then the new CLI's), then `update apply` for
   every installed instance whose pin differs, one after the other, with every guarantee above (signature and digest,
   the running collection, the automatic rollback). An instance that is not
   installed yet is left to its operator (`install` needs its settings). The window is checked before each step: a
   window should end before the host's own schedules with at least the longest `stop_timeout` to spare.

A failure changes nothing that the update itself would not have put back (a failed check: nothing at all; a failed
switch: that update rolls back, the ones before it in the run stay), and the run exits 1: the unit is failed
(`systemctl --failed`), the journal (`journalctl -u sos-adapter-update.service`) and `sos-adapter auto status` say why. A
download or signature failure is tried again by the next run; a pin whose switch failed (rolled back, or units left
stopped) is not, until a new pin or an `update apply` by hand. Another operation holding the host lock is no failure:
the next run tries again. To pause the automatic updates of one host locally: `systemctl disable --now
sos-adapter-update.timer` (a later CLI update keeps it disabled); for good, `mode: manual` in its manifest.

A CLI before 0.2.0 refuses a manifest with `updates`: `self update apply` and `self rollback` refuse to switch to one
while the key is there.

## Package manifest: `adapter.yaml`

Each adapter release ships `<name>-X.Y.Z.tar.gz` with one top directory and an `adapter.yaml` validated against
`schemas/adapter-v1.schema.json`. Example: `examples/test-adapter/adapter.yaml`.

| Key | Meaning |
|---|---|
| `schema` | `sos-adapter/adapter/v1` |
| `adapter`, `version` | adapter type and `X.Y.Z` |
| `compatibility` | supported CLI range (`min` ≤ CLI < `below`) and School OS functions with contract version |
| `runtime` | minimum Python 3 and required commands |
| `files` | every file in the package with its mode |
| `check` | self-check command and expected output |
| `units` | systemd units; placeholders `@INSTANCE@`, `@RELEASE@`, `@CONFIG@`, `@STATE@`, `@BINDING@` |
| `config` | settings example, required keys, secret keys |
| `state` | state format written (`version`), formats read (`reads`), `stop_timeout` |

## Deployment manifest: `hosts/<host>.yaml`

One repository per institution, one file per host (`schemas/deployment-v1.schema.json`, template:
`examples/deployment/`):

```yaml
schema: sos-adapter/deployment/v1
host: example-host
cli:
  repository: <owner>/sos-adapter
  version: 0.2.0
  digest: sha256:<sha256 of sos-adapter-0.2.0.tar.gz>
updates:                                 # optional, "Automatic updates"
  mode: automatic
  window: ["02:00-05:00"]
instances:
  counters:
    adapter: example.counters
    binding: example.counters/default
    repository: <owner>/<adapter repository>
    version: 1.0.0
    digest: sha256:<sha256 of the package>
```

Renovate updates version and digest together (`examples/deployment/renovate.json`) and merges the pull request itself
once its check is green. The merge deploys nothing on a manual host; an automatic host applies it in its next window.
Every pull request is checked first
(`examples/deployment/bin/check-hosts`, the template's `check.yml`): each host file with its own pinned CLI release,
verified against the repository's copies of the trust anchors, and that CLI's `manifest validate`, `self update plan`
and `<instance> update plan` on a scratch root, so a wrong pin is red before the merge. The template
(`examples/deployment/README.md`) is the start of every institution's repository: the hosts, the School OS layer, the
check, the update proposals and the rollout stages (one designated institution first, the others after it).

## Releases

Releases are derived, never written by hand: no pull request edits a version, a changelog or a tag.

- **What releases.** The release inputs, the files the package is built from (`INPUTS` in `tools/release.py`): the
  script (without its version line), `schemas/`, `LICENSE` and the packaging (`tools/dist.py`). The CLI uses the
  standard library only, so it ships no dependency. Everything else releases nothing: documentation, `tests/`,
  `examples/`, `ci.sh`, the workflows, `renovate.json` and the CI's own dependencies (`requirements-ci.txt`, the
  pinned actions). A release is needed exactly when the inputs' digest differs from the last full published release's.
- **The version** comes from the Conventional Commits that changed a release input since that release (a merge
  commit counts only where it changes an input itself, by its own subject): a breaking change (`type!:` or a
  `BREAKING CHANGE:` footer) makes the next major, `feat` the next minor, any other type the next patch. The same
  holds for 0.x: an adapter's `compatibility.cli.below: 1.0.0` counts the whole 0.x line compatible, so a breaking
  change of 0.x makes 1.0.0. The classification is part of the review: every pull request's
  `check (Python 3.x)` shows the release its merge would make (`tools/release.py plan`) and fails on a commit that
  changes a release input without a Conventional Commits subject.
- **The release.** After each successful CI run of a push to `main`, `release.yml` takes main's newest commit with a
  successful CI run. If its inputs differ from the last release's, it builds the package with the derived version
  stamped into the script and a `VERSION` file (`tools/dist.py cli DIR X.Y.Z`), signs `SHA256SUMS` with the release
  key (an SSH signature, namespace `file`, principal `release@sos-adapter`: `allowed_signers`), creates a draft
  release with `sos-adapter-X.Y.Z.tar.gz`, `SHA256SUMS` and `SHA256SUMS.sig`, checks the uploaded digests and only
  then publishes it, which creates the tag `vX.Y.Z` on that commit. The notes list the commits and the inputs' digest.
  Then the published release is downloaded and verified (signature, digests, tag). With no input change, nothing is
  released and the last release is verified once more. The CI's tests do not run again.
- **Reliability.** Release runs wait for each other. Several quick merges are released together by the run that sees
  them green: a run GitHub cancels while it waits loses nothing. A run that stopped leaves at most an unpublished
  draft, which the next run (a re-run, the next merge, or *Run workflow* on `release`) replaces. A published version
  is never replaced: the same content again is done, other content under a published version or a tag of that
  version on another commit fails the run. Published releases are immutable on GitHub, and the `v*` tags cannot be
  moved or deleted. The history up to 0.2.1 is `CHANGELOG.md`, later releases' notes are their changelog.
- **A checkout** keeps `VERSION = "0.0.0"` in the script (`./ci.sh` checks it) and runs as its newest reachable
  release tag (`git describe`), so it accepts the adapters that release accepts. A shallow clone (`--depth`) runs as
  the newest release tag not younger than its commit once it has the tags (`git fetch --tags`); without any release
  tag a checkout is 0.0.0 and accepts no adapter.

Verify a release:

```sh
gh release download vX.Y.Z -R <owner>/sos-adapter -D sos-adapter-X.Y.Z && cd sos-adapter-X.Y.Z
ssh-keygen -Y verify -f allowed_signers -I release@sos-adapter -n file -s SHA256SUMS.sig < SHA256SUMS
sha256sum --check --strict SHA256SUMS
```

Adapter repositories sign their releases the same way with their own key and principal (`release@<repository>`);
`tools/dist.py adapter` builds and validates the package.

## Development

`./ci.sh` checks the manifests and runs the tests (`tests/`: YAML subset, schemas, archive, units, the full CLI
lifecycle against a fake GitHub and a fake systemctl, the release and the deployment template's host check against a fake GitHub). `tests/host_trial.py` runs the same lifecycle
with real systemd on a throwaway host (`sudo python3 tests/host_trial.py`).

Manifests use a strict YAML subset: block mappings and lists, plain or quoted scalars, flow lists, comments. Quote
values another parser could read differently (`yes`, `1.5`, `0755`, dates); anchors, tags and multi-line scalars are
refused.

## Licence

Copyright 2026 Frank Tamás. Licensed under the Apache License, Version 2.0 (`LICENSE`).
