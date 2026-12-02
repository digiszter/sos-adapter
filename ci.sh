#!/bin/sh
# sos-adapter's one check, the same locally and in CI (.github/workflows/ci.yml on Python 3.8 and a current Python 3):
# the checkout carries no version (the release derives it: tools/release.py), every committed manifest is valid, and
# the tests pass (a fake GitHub on the loopback, a fake systemctl, a scratch root: no real host, release or
# credential). The real systemd host trial is tests/host_trial.py (CI runs it as root).
#
#   ./ci.sh            the check
#   ./ci.sh dist DIR   the check, then the package as a release builds it, as version 0.0.0:
#                      DIR/sos-adapter-0.0.0.tar.gz and DIR/SHA256SUMS
set -eu
cd "$(dirname "$0")"
python3 --version
grep -qx 'VERSION = "0.0.0"' sos-adapter || { echo 'sos-adapter: VERSION is not "0.0.0"' >&2; exit 1; }
python3 -B ./sos-adapter manifest validate examples/test-adapter/adapter.yaml examples/deployment/hosts/*.yaml
python3 -B -W error::ResourceWarning -m unittest discover -s tests
if [ "${1:-}" = dist ]; then
    out=${2:?usage: ./ci.sh dist DIR}
    python3 -B tools/dist.py cli "$out" 0.0.0
    cat "$out/SHA256SUMS"
fi
