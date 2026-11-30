# Changelog

## 0.1.1

The release archive is the same bytes whichever Python 3 builds it: the tar headers are written by `tools/dist.py`
itself (tarfile writes them differently since Python 3.12). 0.1.0 rebuilds bit for bit. No change of the CLI.

## 0.1.0

The first release: the package contract (`adapter.yaml`, `sos-adapter/adapter/v1`), the deployment manifest
(`hosts/<host>.yaml`, `sos-adapter/deployment/v1`), and the commands `list`, `<instance> install | status | logs |
validate | update check | update plan | update apply | rollback | uninstall`, `self install | status | update … |
rollback` and `manifest validate`.
