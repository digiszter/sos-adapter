# Changelog

## 0.1.2

Fixes of the safety rules found in review:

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
