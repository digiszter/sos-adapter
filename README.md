# sos-adapter: the local operator CLI of School OS's external adapters

An external adapter of School OS (D-24) is a program on a machine of the school's own network: it reads something the
School OS server cannot reach (printers, a door system) and pushes it to School OS over its documented HTTPS contract.
`sos-adapter` installs, checks, updates and rolls back such adapters on that machine, the same way for every adapter.
It knows no vendor: what an adapter needs comes from its package's manifest (`adapter.yaml`), what a host runs from the
institution's deployment manifest (`hosts/<host>.yaml`). It is one Python 3.8+ file with the standard library only,
OpenSSH (8.2+) for the signatures and systemd for the units: no daemon, no Docker, no central SSH.

Every change is local and pulled: a release, a merged pin or a Renovate pull request installs nothing. The operator of a
host runs `update plan`, then `update apply`. This repository is the CLI's only source: its version (`VERSION`,
`CHANGELOG.md`), its schemas, its tests and check (`ci.sh`), its CI and its signed releases.

## The commands

```text
sos-adapter list                              the host's manifest: the CLI and every instance, pinned and installed
sos-adapter <instance> install                the first install (and, once the settings are filled in, the start)
sos-adapter <instance> status                 the versions, the units, the settings file, an interrupted operation
sos-adapter <instance> logs [-n N] [-f]       the journal of the instance's units
sos-adapter <instance> validate               the installation against its package, its settings and the host
sos-adapter <instance> update check           read-only: the pin against the installed version, the release verified
sos-adapter <instance> update plan            read-only: the pinned release downloaded, verified and checked; what apply would do
sos-adapter <instance> update apply           the controlled switch to the pinned version
sos-adapter <instance> rollback [VERSION] [--state-format N]   back to the previous (or an installed) version
sos-adapter <instance> uninstall              the units and the program removed; the settings and the state stay
sos-adapter self install --host H --deployment FILE [--from DIR] [--api URL]   the bootstrap
sos-adapter self status | update check | update plan | update apply | rollback  the CLI's own version
sos-adapter manifest validate FILE...         an adapter.yaml or a hosts/<host>.yaml against its schema
```

`--json` gives `list`, `status`, `validate`, `update check`, `update plan` and `self status` as JSON. `update check`
exits 0 when the pin is installed, 3 when an update is pending, 1 on an error. `check`, `plan`, `status`, `validate`,
`logs` and `list` never change the installation (the tests compare the whole scratch host before and after); every
changing command takes the host's lock (`/var/lib/sos-adapter/lock`): one operation at a time.

## Concepts

| | Where | Example |
|---|---|---|
| **adapter type** | the package's `adapter.yaml` `adapter` | `konica-minolta.print-counters` |
| **instance id** | the deployment manifest's `instances` key, local to the host | `printers` |
| **School OS binding** | the deployment manifest's `binding`: `<function>/<binding instance>`, the School OS settings' `adapters.<function>.<instance>` | `core.print_counters/default` |

The three are separate: a host may run two instances of one type (two sites), each bound to its own School OS binding;
nothing is hard-coded, the instance id comes from the manifest only.

## On the host

| What | Where | Written by sos-adapter |
|---|---|---|
| the CLI, one directory per version | `/opt/sos-adapter/cli/releases/X.Y.Z/` (`current`, `previous`: links) | once per version, never changed after |
| the command | `/usr/local/sbin/sos-adapter` → `/opt/sos-adapter/cli/current/sos-adapter` | a link |
| an adapter, one directory per version | `/opt/sos-adapter/adapters/<instance>/releases/X.Y.Z/` (`current`, `previous`) | once per version |
| its units | `/etc/systemd/system/sos-<instance>_<name>.service` / `.timer` | the active version's, rendered |
| the host's settings | `/etc/sos-adapter/sos-adapter.conf` (`host=`, `deployment=`, `api=`) | at the bootstrap only |
| the trust anchors | `/etc/sos-adapter/trust/<owner>__<repository>.allowed_signers` | never: the operator places them |
| the download token | `/etc/sos-adapter/github-token` or `tokens/<owner>__<repository>` (root, 600) | never |
| an instance's settings and secrets | `/etc/sos-adapter/instances/<instance>/env` (root, 600) | once, from the package's example; never written over or deleted |
| an instance's state (spool, status) | `/var/lib/sos-adapter-<instance>/` (systemd's state directory, the unit's dynamic user) | never |
| what the CLI knows of an instance | `/var/lib/sos-adapter/instances/<instance>.json` | the units it installed, the state format, an operation in progress |
| the deployment manifest | a local clone of the institution's deployment repository, e.g. `/srv/sos-deployment/hosts/<host>.yaml` | never: `git pull` |

## Bootstrap

On a new host, as root:

1. The deployment repository, cloned read-only with a deploy key or a read token of that repository:
   `git clone <deployment repository> /srv/sos-deployment`. The host's file `hosts/<host>.yaml` is written there by a
   pull request first.
2. The trust anchors, from this repository's `allowed_signers` (never from a release: a package cannot vouch for
   itself), and from each adapter repository's, the fingerprints compared:

   ```sh
   sudo install -d -m 755 /etc/sos-adapter/trust
   sudo install -m 644 allowed_signers /etc/sos-adapter/trust/digiszter__sos-adapter.allowed_signers
   awk '{print $3, $4}' /etc/sos-adapter/trust/digiszter__sos-adapter.allowed_signers | ssh-keygen -lf -
   # SHA256:X/iRcqsb2W3HGsL0Y1PR1R3KP2qTeZqypnzULRplLvM
   ```

3. The download token (the releases are private): a fine-grained token, resource owner the organisation, only the
   repositories this host installs from, *Contents: Read-only*, an expiry date.

   ```sh
   sudo sh -c 'umask 077; cat > /etc/sos-adapter/github-token'   # paste the token, Enter, Ctrl-D
   ```

4. The CLI itself: its release downloaded on any machine (`gh release download vX.Y.Z -R digiszter/sos-adapter`),
   verified by hand once ("Releases"), unpacked, and its own `self install` installs the pinned version, verified again:

   ```sh
   tar xzf sos-adapter-X.Y.Z.tar.gz
   sudo python3 sos-adapter-X.Y.Z/sos-adapter self install --host <host> --deployment /srv/sos-deployment/hosts/<host>.yaml
   sudo sos-adapter list
   ```

   Without network access to GitHub: `--from DIR`, a directory with the three files of the pinned release.

## Install, update, rollback

```sh
sudo sos-adapter printers install          # the program, the units, the settings file from the example
sudoedit /etc/sos-adapter/instances/printers/env
sudo sos-adapter printers install          # the settings complete: the units are enabled and started
sudo sos-adapter printers validate
```

An update starts with a merged pull request of the deployment repository (Renovate's, or a person's):

```sh
git -C /srv/sos-deployment pull --ff-only
sudo sos-adapter list                      # pinned against installed
sudo sos-adapter printers update plan      # read-only: verified, checked, the steps
sudo sos-adapter printers update apply
```

`update apply` (and `install`):

1. Downloads the pinned release into a work directory and verifies it before anything changes: the signature of
   `SHA256SUMS` by the host's trust anchor, the package named there by the pinned digest, GitHub's digest of it, its
   sha256. A release whose version and digest do not belong together is refused.
2. Unpacks it without trusting the archive: one top directory, regular files only (no links, devices, absolute paths
   or `..`), size and count limits, only the files `adapter.yaml` lists, with the modes it gives (never setuid).
3. Validates `adapter.yaml`: its schema version (an unknown or newer one is refused, with what to do), the adapter type
   and the binding against the manifest, the CLI range, the host's runtime, the units, the persistent state's format.
   The units are read the way systemd reads them (sections, comments, continued lines, the last assignment wins, an
   empty one resets), and only that reading counts:
   - every service runs under a dynamic user: the last `DynamicUser=` of its `[Service]` is yes, and its `User=` and
     `Group=` are absent or `sos-<instance>` (an existing account named there would be used as it is, root too);
   - no `+`/`!` command prefix, no `AmbientCapabilities=`, `SupplementaryGroups=`, `PermissionsStartOnly=` or
     `PAMName=`;
   - a unit starts nothing of the host's: its dependencies (`Wants=`, `Requires=`, `OnFailure=`, `Conflicts=`…) name the
     package's own units or a passive target (`network-online.target` and the like), a timer triggers one of the
     package's units, `Also=` names the package's units, and no unit takes another name (`Alias=`).
   A line systemd would ignore (outside a section, a broken header) refuses the package.
4. Runs the package's self-check (`check`) as `nobody`, with no settings. No script of the package runs as root:
   the CLI installs files and units declaratively.
5. Switches in a controlled way: the timers are stopped first, a running collection (a oneshot service) gets up to
   `state.stop_timeout` seconds to end, then the services stop. A unit still running after its stop (whatever
   `systemctl` answered) refuses the switch: what was stopped is started again and nothing else changes. Then the
   `current` link moves in one step, the units are
   rendered, `daemon-reload`, and every unit is put back as it was (enabled or not, running or not). An operator's
   switched-off timer stays off.
6. Checks that the units that ran before run again. If not, and the old version reads the state format the new one
   writes, it rolls back by itself: the old version, its units, their former state. If the old version cannot read
   it, the units stay stopped and it says what to decide. If the failed version's units cannot be stopped, nothing
   else happens.

The record keeps the state's possible formats: the format of the last version that ran, and the format of every
version whose units were started since then and did not run as they should (it may have converted the state before
it failed). `rollback` switches back the same way, to `previous` or a named installed version, only if that version
reads every possible format. After restoring or checking the state by hand, `rollback VERSION --state-format N`
records the format it is in (a format the target reads). `uninstall` removes the units and the program; the settings, the token, the state and the
record stay (removed by hand when no longer needed). Nothing ever deletes the settings, a token or a spool.

The CLI updates itself the same way (`self update check | plan | apply`, `self rollback`), from its own repository and
its own trust anchor, into its own directory: an adapter package can never write there (its files go under its
instance's directory, its units are named `sos-<instance>_*`, its processes never run as root).

## The package contract: `adapter.yaml`

Every adapter release carries one `adapter.yaml` at the top of its package (`<name>-X.Y.Z.tar.gz`, one top directory
`<name>-X.Y.Z/`), validated against `schemas/adapter-v1.schema.json` (`schema: sos-adapter/adapter/v1`). The example:
`examples/test-adapter/adapter.yaml`.

| Key | What |
|---|---|
| `schema` | `sos-adapter/adapter/v1`; another version is refused safely, before anything is written |
| `adapter` | the adapter type, `<vendor or family>.<function>` |
| `version` | `X.Y.Z`, the release's tag without `v` |
| `compatibility.cli` | `min` ≤ the CLI's version < `below` |
| `compatibility.api` | the School OS integration functions it speaks, with their contract version (`core.print_counters`, `1.0`) |
| `runtime` | the oldest Python 3 and the commands the host needs |
| `files` | every file of the package with its mode (`0644`, `0755`); nothing else is accepted |
| `check` | the self-check: `{release}/<an executable file>` and its arguments, and what its output must contain |
| `units` | the systemd units (`name`, `file`, `enable`); placeholders in the unit files: `@INSTANCE@`, `@RELEASE@` (the instance's `current`), `@CONFIG@` (its settings file), `@STATE@` (its state directory's name), `@BINDING@` |
| `config` | the settings file's example and the keys that must be filled in (`required`) or are secrets (`secrets`) |
| `state` | the persistent state's format: the one this release writes (`version`), the ones it reads (`reads`), and `stop_timeout` |

The state contract is what makes a rollback safe: an update needs the installed state's possible formats in the new
release's `reads`, a rollback (and the automatic one) in the old release's.

## The deployment manifest: `hosts/<host>.yaml`

One institution has one deployment repository for all its adapter hosts, one file per host
(`schemas/deployment-v1.schema.json`, `schema: sos-adapter/deployment/v1`; the template: `examples/deployment/`):

```yaml
schema: sos-adapter/deployment/v1
host: print-vm
cli:
  repository: digiszter/sos-adapter
  version: 0.1.0
  digest: sha256:<the sha256 of sos-adapter-0.1.0.tar.gz>
instances:
  printers:
    adapter: konica-minolta.print-counters
    binding: core.print_counters/default
    repository: digiszter/adapter-konica-minolta
    version: 1.1.0
    digest: sha256:<the sha256 of its package>
```

A host reads only its own file (its `host` must be the one in `sos-adapter.conf`). Every pin is a version and the
sha256 of its package: Renovate moves the two together (`examples/deployment/renovate.json`: a custom datasource on
GitHub's release API, whose asset `digest` it reads, private repositories too; a changed digest under the same version
is never an update). No automerge and no deploy: a merged pin waits for the host's operator.

## Releases

A release is the tag `vX.Y.Z` on a commit of `main` whose `VERSION`, the script's `VERSION` and first `CHANGELOG.md`
entry are `X.Y.Z` (`.github/workflows/release.yml`): the package is built by `./ci.sh dist` (a reproducible archive:
the same commit gives the same bytes), `SHA256SUMS` is signed with the release key, and the GitHub Release gets three
files: `sos-adapter-X.Y.Z.tar.gz`, `SHA256SUMS`, `SHA256SUMS.sig`. A published version is never replaced.

The signature is an SSH signature (`ssh-keygen -Y sign`, namespace `file`, principal `release@sos-adapter`), checked
with the host's own OpenSSH, offline. Check a release anywhere:

```sh
gh release download vX.Y.Z -R digiszter/sos-adapter -D sos-adapter-X.Y.Z && cd sos-adapter-X.Y.Z
ssh-keygen -Y verify -f /path/to/allowed_signers -I release@sos-adapter -n file \
    -s SHA256SUMS.sig < SHA256SUMS && sha256sum --check --strict SHA256SUMS
```

The release key's fingerprint: `SHA256:X/iRcqsb2W3HGsL0Y1PR1R3KP2qTeZqypnzULRplLvM`. It is an Ed25519 key of its own, for this repository's
releases only; its private half lives only in the repository's Actions secret `RELEASE_SIGNING_KEY`. A rotation: a new
key, its line added to `allowed_signers` (the old line stays while releases signed by it are in use), the new file
copied to the hosts, the secret replaced.

An adapter's release is made the same way in its own repository, with its own key and principal
(`release@<repository name>`, or the pin's `signer`): the package (`./ci.sh dist` or `tools/dist.py adapter`, which
validates its `adapter.yaml`), `SHA256SUMS`, `SHA256SUMS.sig`.

## Development

- `./ci.sh`: the version is the same in `VERSION`, `sos-adapter` and `CHANGELOG.md`; the committed manifests are valid;
  the tests pass (`tests/`: the YAML subset, the schemas, the archive, the units, and the whole CLI on a scratch root
  with a fake GitHub on the loopback and a fake systemctl: the bootstrap, the self-update, an adapter's lifecycle, the
  refusals, read-only check and plan, the lock, the controlled stop, the automatic rollback, the kept data). CI runs it
  on Python 3.8 and a current Python 3 (the latter also with PyYAML and jsonschema, `requirements-ci.txt`: the parser
  and the validator must agree with them), `shellcheck`, and `tests/host_trial.py` as root on the runner: the same
  lifecycle with the real systemd.
- `tests/host_trial.py` runs on any throwaway systemd machine (`sudo python3 tests/host_trial.py`); it needs a clean
  host and leaves its installation there.
- The YAML of the manifests is a strict subset (the standard library has no YAML parser, and a minimal Ubuntu has no
  PyYAML): block mappings and lists, plain or quoted scalars, flow lists, `{}`, comments. A value another YAML parser
  would read differently (`yes`, `1.5`, `0755`, a date) must be quoted; anchors, tags and multi-line scalars are refused.
- A release: `VERSION`, the script's `VERSION` and a `CHANGELOG.md` entry in a pull request; after its merge, the tag
  `vX.Y.Z` on that commit of `main`.

## Origin and licence

Written by Frank Tamás for School OS (Digiszter). It generalises the installer of the Konica Minolta adapter
(`km-push-install`): the same verification, versioned layout and rollback, for every adapter. See `LICENSE`.
