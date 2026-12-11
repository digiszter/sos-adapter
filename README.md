# sos-adapter

The local operator CLI for School OS external adapters. An external adapter is a program on a host in the institution's
own network that collects data the School OS server cannot reach and pushes it to School OS over HTTPS. `sos-adapter`
installs, checks, updates and rolls back such adapters, the same way for every adapter: what an adapter needs comes
from its package manifest (`adapter.yaml`), what a host runs from the institution's deployment manifest
(`hosts/<host>.yaml`).

Requirements: Python 3.8+ (standard library only), OpenSSH 8.2+ for signatures, systemd for units, git for automatic
updates. No daemon, no Docker, no central SSH: a host pulls its pins and applies them itself.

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

`--json` is available for the read-only commands, which never change the installation. Every changing command takes
the host lock (`/var/lib/sos-adapter/lock`).

## Concepts

- **Adapter type** (`adapter.yaml` → `adapter`): `<vendor>.<function>`, e.g. `example.counters`.
- **Instance id** (deployment manifest → `instances` key): local to the host, e.g. `counters`.
- **School OS binding** (deployment manifest → `binding`): `<function>/<binding instance>`, the School OS setting
  `adapters.<function>.<instance>` the instance sends to.

A host may run several instances of one type, each with its own binding.

## Files on the host

```text
/usr/local/sbin/sos-adapter                       → /opt/sos-adapter/cli/current/sos-adapter
/opt/sos-adapter/cli/releases/X.Y.Z/              the CLI, one directory per version (current, previous)
/opt/sos-adapter/adapters/<instance>/releases/X.Y.Z/   an adapter, one directory per version (current, previous)
/etc/systemd/system/sos-<instance>_<name>.*       the active version's units
/etc/systemd/system/sos-adapter-update.{service,timer}   the CLI's own timer (sos-adapter auto run)
/etc/sos-adapter/sos-adapter.conf                 host, deployment manifest path
/etc/sos-adapter/trust/<owner>__<repo>.allowed_signers   trust anchors, placed by the operator
/etc/sos-adapter/github-token                     read-only download token (root, 600), placed by the operator
/etc/sos-adapter/instances/<instance>/env         an instance's settings and secrets (root, 600)
/var/lib/sos-adapter-<instance>/                  an instance's persistent state, systemd state directory
/var/lib/sos-adapter/instances/<instance>.json    what the CLI records about an instance
/var/lib/sos-adapter/auto.json                    the automatic update's last runs and failed pins
```

The CLI never deletes or overwrites settings, tokens or state.

## Bootstrap

As root on a new host:

1. Clone the institution's deployment repository read-only (deploy key or read token), e.g. to `/srv/sos-deployment`.
   The host's `hosts/<host>.yaml` is added there first.
2. Place the trust anchor from each repository's `allowed_signers` (never from a release) and compare the fingerprint:

   ```sh
   install -d -m 755 /etc/sos-adapter/trust
   install -m 644 allowed_signers /etc/sos-adapter/trust/<owner>__sos-adapter.allowed_signers
   awk '{print $3, $4}' /etc/sos-adapter/trust/<owner>__sos-adapter.allowed_signers | ssh-keygen -lf -
   ```

3. For private releases, a fine-grained token with *Contents: Read-only* on the repositories the host installs from,
   with an expiry date:

   ```sh
   sh -c 'umask 077; cat > /etc/sos-adapter/github-token'
   ```

4. Download and verify the CLI release by hand (see "Releases"), then let it install itself (offline: `--from DIR`, a
   directory with the three release files):

   ```sh
   tar xzf sos-adapter-X.Y.Z.tar.gz
   python3 sos-adapter-X.Y.Z/sos-adapter self install --host <host> --deployment /srv/sos-deployment/hosts/<host>.yaml
   sos-adapter list
   ```

## Install and update

```sh
sos-adapter counters install
sudoedit /etc/sos-adapter/instances/counters/env
sos-adapter counters install          # settings complete: units enabled and started
sos-adapter counters validate
```

An update is a merged pin in the deployment repository. On a host with manual updates:

```sh
git -C /srv/sos-deployment pull --ff-only
sos-adapter counters update plan
sos-adapter counters update apply
```

What `install` and `update apply` guarantee:

- The release is verified before anything changes: the SSH signature of `SHA256SUMS` against the local trust anchor,
  and the package against the pinned digest.
- The archive is unpacked defensively: one top directory, regular files only, no links or `..`, size limits, only the
  files `adapter.yaml` lists, never setuid.
- `adapter.yaml` is validated: schema version, type and binding, CLI range, runtime, units, state format.
- No package script runs as root. Units must run under a systemd dynamic user and may use only an allowlist of keys and
  values (`UNIT_KEYS` in the script).
- The switch is controlled: timers stop first, a running collection may finish (`state.stop_timeout`), then services
  stop; afterwards units return to their previous enabled/running state.
- If the new version's units fail and the old version can read the state, the CLI rolls back automatically.

`rollback` switches to `previous` or a named installed version, if that version reads the current state format. The
CLI updates itself the same way (`self update …`, `self rollback`), from its own repository and trust anchor.

## Automatic updates

The host's deployment manifest decides whether the host applies merged pins by itself (sos-adapter 0.2.0 or later):

```yaml
updates:
  mode: automatic                        # manual (the default): only the operator runs update apply
  window: ["07:00-11:30", "13:00-20:30"] # the host's local time; an end before the start passes midnight
```

The CLI installs its own oneshot timer, `sos-adapter-update.timer` (every 15 minutes); `sudo sos-adapter auto run`
installs and enables it if it is missing. Each run:

1. pulls the deployment clone, fast-forward only; a clone with local changes, a history that is not a fast-forward or
   a manifest the CLI refuses leaves the clone unchanged;
2. in manual mode, lists what is pending and stops;
3. in automatic mode, inside a window: checks every pending update first (signature, digest, package, readable state)
   and applies none if one fails; then `self update apply` if the CLI's pin differs, then `update apply` for every
   installed instance whose pin differs, with every guarantee above. Instances not installed yet are left to the
   operator. The window is checked before each step.

A failed run exits 1 (`systemctl --failed`, `journalctl -u sos-adapter-update.service`, `sos-adapter auto status`). A
download or signature failure is retried by the next run; a pin whose switch failed is not, until a new pin or a manual
`update apply`. To pause one host: `systemctl disable --now sos-adapter-update.timer`; for good: `mode: manual`.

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

One repository per institution, one file per host, validated against `schemas/deployment-v1.schema.json`:

```yaml
schema: sos-adapter/deployment/v1
host: example-host
cli:
  repository: <owner>/sos-adapter
  version: 0.2.0
  digest: sha256:<sha256 of sos-adapter-0.2.0.tar.gz>
updates:                                 # optional, see "Automatic updates"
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

`examples/deployment/` is the template for such a repository: the hosts, the School OS layer, the check
(`bin/check-hosts` verifies every pin with its own pinned CLI before the merge), Renovate's update proposals and the
rollout stages. See `examples/deployment/README.md`.

## Releases

Releases are derived, never written by hand. A release is made when the release inputs (`INPUTS` in
`tools/release.py`: the script, `schemas/`, `LICENSE`, `tools/dist.py`) differ from the last release's. The version
follows the Conventional Commits that changed them: a breaking change makes the next major, `feat` the next minor,
anything else the next patch. Every pull request's CI shows the release its merge would make
(`tools/release.py plan`). After a green CI run on `main`, `release.yml` builds the package (`tools/dist.py`), signs
`SHA256SUMS` with the release key (SSH signature, namespace `file`, principal `release@sos-adapter`, see
`allowed_signers`), publishes the release with tag `X.Y.Z` and verifies it. Release notes: `CHANGELOG.md` and each
release's notes. The earlier releases keep their tags `vX.Y.Z`: the CLI, `tools/release.py` and the hosts' check
look for a version's tag `X.Y.Z` first, then `vX.Y.Z` (an adapter's releases likewise), and the deployment template's
Renovate reads both as `X.Y.Z`.

A host whose CLI is 0.2.2 or earlier looks for `vX.Y.Z` only: it cannot download a CLI or adapter release tagged
`X.Y.Z`, and its `auto run` fails until the CLI is moved once by hand. With the deployment clone at the new CLI pin,
download and verify that release (below), then `sudo sos-adapter self install --from DIR` (DIR: the three release
files); from then on it updates itself. A deployment repository's `bin/check-hosts` needs this template's current copy
before it can check a pin tagged `X.Y.Z`.

A checkout keeps `VERSION = "0.0.0"` in the script and runs as its newest reachable release tag (`git describe`; a
shallow clone needs `git fetch --tags`).

Verify a release:

```sh
gh release download X.Y.Z -R <owner>/sos-adapter -D sos-adapter-X.Y.Z && cd sos-adapter-X.Y.Z
ssh-keygen -Y verify -f allowed_signers -I release@sos-adapter -n file -s SHA256SUMS.sig < SHA256SUMS
sha256sum --check --strict SHA256SUMS
```

(An earlier release tagged `vX.Y.Z`: `gh release download vX.Y.Z`.)

Adapter repositories sign their releases the same way with their own key and principal (`release@<repository>`);
`tools/dist.py adapter` builds and validates an adapter package.

## Development

```sh
./ci.sh                               # manifests and tests (fake GitHub, fake systemctl, scratch root)
./ci.sh dist DIR                      # the check, then the package as version 0.0.0
sudo python3 tests/host_trial.py      # the same lifecycle with real systemd, on a throwaway host
```

Manifests use a strict YAML subset: block mappings and lists, plain or quoted scalars, flow lists, comments. Quote
values another parser could read differently (`yes`, `1.5`, `0755`, dates); anchors, tags and multi-line scalars are
refused.

## Licence

Copyright 2026 Frank Tamás. Licensed under the Apache License, Version 2.0 (`LICENSE`).
