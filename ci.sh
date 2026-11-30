#!/bin/sh
# sos-adapter's one check, the same locally and in CI (.github/workflows/ci.yml on Python 3.8 and a current Python 3,
# release.yml before a package is built): the version is the same in VERSION, sos-adapter and CHANGELOG.md, every
# committed manifest is valid, and the tests pass (a fake GitHub on the loopback, a fake systemctl, a scratch root: no
# real host, release or credential). The real systemd host trial is tests/host_trial.py (CI runs it as root).
#
#   ./ci.sh            the check
#   ./ci.sh dist DIR   the check, then the release package: DIR/sos-adapter-<version>.tar.gz and DIR/SHA256SUMS
set -eu
cd "$(dirname "$0")"
python3 --version
version=$(cat VERSION)
printf '%s' "$version" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' || { echo "VERSION: not X.Y.Z: $version" >&2; exit 1; }
grep -qx "VERSION = \"$version\"" sos-adapter || { echo "sos-adapter: VERSION is not $version" >&2; exit 1; }
[ "$(grep -m1 '^## ' CHANGELOG.md | cut -d' ' -f2)" = "$version" ] || { echo "CHANGELOG.md: the first entry is not $version" >&2; exit 1; }
python3 -B ./sos-adapter manifest validate examples/test-adapter/adapter.yaml examples/deployment/hosts/*.yaml
python3 -B -W error::ResourceWarning -m unittest discover -s tests
if [ "${1:-}" = dist ]; then
    out=${2:?usage: ./ci.sh dist DIR}
    python3 -B tools/dist.py cli "$out"
    cat "$out/SHA256SUMS"
fi
