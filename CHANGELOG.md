# Changelog

The entries up to 0.2.1 only. From then on, each release's notes on GitHub are its changelog: the release workflow
writes them from the commits that changed a release input (README.md, "Releases"); nothing is added here by hand.

## 0.2.1

`auto run` downloads and checks every pending update (the signature, the digest, the package, an instance's readable
state) before it switches anything: when one of them fails its check, none is applied, not even the CLI's, and the next
run tries again. Before, the updates before the failing one in the run's order (the CLI first) were applied.

## 0.2.0

Automatic updates (README.md, "Automatic updates"): a merged pin can be applied by the host itself, pull-based, with
no daemon and no central access.

- The deployment manifest's new optional `updates` key: `mode: manual` (the default, as before) or `automatic` with
  one or more time windows (`window: ["HH:MM-HH:MM", ...]`, the host's local time). A CLI before 0.2.0 refuses a
  manifest with `updates`, so `self update apply` and `self rollback` refuse to switch to one while the key is there.
- `sos-adapter auto run`, started by the CLI's own oneshot timer (`sos-adapter-update.timer`, every 15 minutes,
  installed and enabled with the CLI, removed by a rollback below 0.2.0; after an update from a CLI before 0.2.0, which
  does not know it, run `sos-adapter auto run` once): `git pull --ff-only` of the deployment clone,
  then, in automatic mode and inside a window, `self update apply` (the rest of the run is the new CLI's) and
  `update apply` for every installed instance whose pin differs. The merged manifest is checked before the pull: a
  clone with local changes, a history that is not a fast-forward or a manifest the CLI refuses leave the clone and the
  host as they were. A pin whose switch failed is not tried again until a new pin or an update by hand. The run exits
  1 (a failed unit) on any failure; another operation holding the lock is no failure, the next run tries again.
- `sos-adapter auto status [--json]`: mode, window, timer, pending updates, the last run and the recent ones
  (`/var/lib/sos-adapter/auto.json`); `list` shows the mode and the last run.
- `auto` is a command now, not an instance id.

## 0.1.5

No change in the CLI. A merged change that bumps the version is released by the release workflow on `main`
(README.md, "Releases").

## 0.1.4

The unit rules are an allowlist: a unit may use only the sections of its kind (`[Unit]`, `[Service]` or `[Timer]`,
`[Install]`) and the keys and values listed in `UNIT_KEYS`; anything else refuses the package, and a key systemd adds
later is refused until a CLI release allows it. Refused now among others: `SuccessAction=`, `FailureAction=`,
`StartLimitAction=` and `JobTimeoutAction=` (a reboot or power-off of the host), `StandardInput=`/`StandardOutput=`/
`StandardError=` to a file and `LoadCredential=` (opened as root), `BindPaths=`, `Slice=`, `Nice=`, `OOMScoreAdjust=`,
`RefuseManualStop=`, `WakeSystem=`. `EnvironmentFile=` and `StateDirectory=` may name only the instance's own settings
and state.

## 0.1.3

The unit rules hold for the unit as systemd reads it (`DynamicUser=yes` followed by `DynamicUser=no` was accepted,
and systemd ran the service as root):

- A unit file is parsed the way systemd parses it: sections, comments, continued lines, the last assignment wins, an
  empty assignment resets. A line systemd would ignore refuses the package.
- Every service needs a dynamic user: the last `DynamicUser=` of `[Service]` is yes, and `User=`/`Group=` are absent or
  `sos-<instance>`. A service without a dynamic user (a static `User=` included) is refused: no script of the package
  can make an account, so it would name an existing one.
- `SupplementaryGroups=` and `PAMName=` are refused too, as were `AmbientCapabilities=` and `PermissionsStartOnly=`.
- A unit starts nothing of the host's: dependencies name the package's own units or a passive target, a timer's
  `Unit=` and `[Install] Also=` name the package's units, `Alias=` is refused.
- Where `systemd-analyze security --offline` exists (CI), the tests have systemd confirm that every accepted service
  runs under a transient non-root user.

## 0.1.2

Fixes of the safety rules:

- A service with `User=` or `Group=` root (`root`, `0`, `%u`, `%U`) is refused even with `DynamicUser=yes`: systemd
  runs it as root when the user exists.
- A unit that is still running after `systemctl stop` refuses `update apply`, `install`, `rollback` and `uninstall`
  before anything else changes; what was stopped is started again. The unit's state decides: a stop that exits non-zero
  while the unit is stopped is only a note. A failed version whose units do not stop is not rolled back.
- The record keeps the state's possible formats (`state_formats` in `status --json`): the format of the last version
  that ran and of every version started since then that did not run as it should. A rollback (and an update) needs
  every possible format in the target's `reads`; after restoring the state by hand,
  `rollback VERSION --state-format N` records its format. A record of 0.1.0 or 0.1.1 is read as before.
- After a failed switch the next `update apply` or `rollback` puts the units back as they were before the failed
  switch (they were left stopped).

## 0.1.1

The release archive is the same bytes whichever Python 3 builds it: the tar headers are written by `tools/dist.py`
itself (tarfile writes them differently since Python 3.12). 0.1.0 rebuilds bit for bit. No change of the CLI.

## 0.1.0

The first release: the package contract (`adapter.yaml`, `sos-adapter/adapter/v1`), the deployment manifest
(`hosts/<host>.yaml`, `sos-adapter/deployment/v1`), and the commands `list`, `<instance> install | status | logs |
validate | update check | update plan | update apply | rollback | uninstall`, `self install | status | update … |
rollback` and `manifest validate`.
