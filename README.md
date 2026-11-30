# sos-adapter

The local operator CLI for School OS external adapters. An external adapter is a program on a host in the institution's
own network that collects data the School OS server cannot reach and pushes it to School OS over HTTPS. `sos-adapter`
installs, checks, updates and rolls back such adapters, the same way for every adapter: what an adapter needs comes
from its package manifest (`adapter.yaml`), what a host runs from the institution's deployment manifest
(`hosts/<host>.yaml`).

One Python 3.8+ file, standard library only; OpenSSH 8.2+ for signatures, systemd for units. No daemon, no Docker, no
central SSH. Nothing is installed automatically: a release or a merged pin changes nothing until the host's operator
runs `update apply`.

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

An update starts with a merged pull request in the deployment repository:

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
  version: 0.1.0
  digest: sha256:<sha256 of sos-adapter-0.1.0.tar.gz>
instances:
  counters:
    adapter: example.counters
    binding: example.counters/default
    repository: <owner>/<adapter repository>
    version: 1.0.0
    digest: sha256:<sha256 of the package>
```

Renovate updates version and digest together (`examples/deployment/renovate.json`); no automerge, no deployment.

## Releases

A pull request releases by bumping the version: `VERSION`, the script's `VERSION` and the top `CHANGELOG.md` entry.
When it is merged, the release workflow on `main` builds a reproducible archive (`./ci.sh dist`), signs `SHA256SUMS`
with an SSH key, tags the commit `vX.Y.Z` and publishes `sos-adapter-X.Y.Z.tar.gz`, `SHA256SUMS` and `SHA256SUMS.sig`.
A push to `main` whose version is released already does nothing. Pushing the tag `vX.Y.Z` of a commit on `main` by hand
releases the same way. Each version is released once and never replaced.

Verify a release:

```sh
gh release download vX.Y.Z -R <owner>/sos-adapter -D sos-adapter-X.Y.Z && cd sos-adapter-X.Y.Z
ssh-keygen -Y verify -f allowed_signers -I release@sos-adapter -n file -s SHA256SUMS.sig < SHA256SUMS
sha256sum --check --strict SHA256SUMS
```

Adapter repositories release the same way with their own key and principal (`release@<repository>`);
`tools/dist.py adapter` builds and validates the package.

## Development

`./ci.sh` checks version consistency and manifests and runs the tests (`tests/`: YAML subset, schemas, archive, units,
and the full CLI lifecycle against a fake GitHub and a fake systemctl). `tests/host_trial.py` runs the same lifecycle
with real systemd on a throwaway host (`sudo python3 tests/host_trial.py`).

Manifests use a strict YAML subset: block mappings and lists, plain or quoted scalars, flow lists, comments. Quote
values another parser could read differently (`yes`, `1.5`, `0755`, dates); anchors, tags and multi-line scalars are
refused.

## Licence

Copyright 2026 Frank Tamás. Licensed under the Apache License, Version 2.0 (`LICENSE`).
