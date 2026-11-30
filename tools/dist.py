#!/usr/bin/env python3
"""Reproducible release packages for sos-adapter and for adapters.

    dist.py cli OUT              sos-adapter-<VERSION>.tar.gz of this repository
    dist.py adapter SRC NAME OUT NAME-<version>.tar.gz of the adapter source directory SRC (its adapter.yaml lists the
                                 files and their modes)

The archive has one top directory NAME-<version>/, regular files only, sorted, owner 0, mtime 0, modes 0644/0755, and
a gzip header without a name or a time: the same sources give the same bytes. OUT/SHA256SUMS lists every .tar.gz of
OUT afterwards (the release signs that file).
"""

import gzip
import hashlib
import importlib.machinery
import importlib.util
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
CLI_FILES = ("sos-adapter", "VERSION", "README.md", "CHANGELOG.md", "LICENSE",
             "schemas/adapter-v1.schema.json", "schemas/deployment-v1.schema.json")


def cli_module(path=None):
    loader = importlib.machinery.SourceFileLoader("sos_adapter_cli", path or os.path.join(HERE, "sos-adapter"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _field(value, size):
    """A numeric USTAR field: octal digits, zero padded, then a NUL (as Python 3.8's tarfile writes it)."""
    text = "%0*o" % (size - 1, value)
    if len(text) > size - 1:
        raise SystemExit("a value does not fit into a tar header: %d" % value)
    return text.encode("ascii") + b"\0"


def _text(value, size):
    data = value.encode("utf-8")
    if len(data) > size:
        raise SystemExit("a name does not fit into a tar header: %s" % value)
    return data + b"\0" * (size - len(data))


def _header(name, size, mode):
    """One USTAR header of a regular file, written here byte by byte, so the archive does not depend on the Python
    version that builds it (tarfile writes devmajor/devminor differently since 3.12)."""
    prefix = ""
    if len(name.encode("utf-8")) > 100:
        # The shortest prefix that fits, as tarfile splits it.
        parts = name.split("/")
        for cut in range(1, len(parts)):
            head, tail = "/".join(parts[:cut]), "/".join(parts[cut:])
            if len(head.encode("utf-8")) <= 155 and len(tail.encode("utf-8")) <= 100:
                prefix, name = head, tail
                break
        else:
            raise SystemExit("a path is too long for a tar header: %s" % name)
    head = (_text(name, 100) + _field(mode, 8) + _field(0, 8) + _field(0, 8) + _field(size, 12) + _field(0, 12)
            + b" " * 8 + b"0" + b"\0" * 100 + b"ustar\0" + b"00" + _text("root", 32) + _text("root", 32)
            + _field(0, 8) + _field(0, 8) + _text(prefix, 155) + b"\0" * 12)
    check = ("%06o\0" % sum(head)).encode("ascii")
    return head[:148] + check + head[155:]


def tar_bytes(top, entries):
    """entries: (relative path, bytes, mode). The uncompressed archive: sorted entries, owner root (0), mtime 0, then
    two empty blocks and padding to a 10240-byte record, as tarfile does."""
    out = io.BytesIO()
    for rel, data, mode in sorted(entries):
        out.write(_header(top + "/" + rel, len(data), mode))
        out.write(data)
        out.write(b"\0" * (-len(data) % 512))
    out.write(b"\0" * 1024)
    out.write(b"\0" * (-out.tell() % 10240))
    return out.getvalue()


def tarball(path, top, entries):
    """entries: (relative path, bytes, mode)."""
    raw = tar_bytes(top, entries)
    with open(path, "wb") as handle:
        with gzip.GzipFile(filename="", mode="wb", fileobj=handle, mtime=0, compresslevel=9) as gz:
            gz.write(raw)
    with open(path, "rb") as handle:
        return "sha256:" + hashlib.sha256(handle.read()).hexdigest()


def sums(out):
    lines = []
    for name in sorted(os.listdir(out)):
        if name.endswith(".tar.gz"):
            with open(os.path.join(out, name), "rb") as handle:
                lines.append("%s  %s\n" % (hashlib.sha256(handle.read()).hexdigest(), name))
    with open(os.path.join(out, "SHA256SUMS"), "w") as handle:
        handle.writelines(lines)


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def cli(src, out):
    version = read(os.path.join(src, "VERSION")).decode().strip()
    script = read(os.path.join(src, "sos-adapter")).decode()
    if 'VERSION = "%s"' % version not in script:
        raise SystemExit("VERSION (%s) and sos-adapter's VERSION differ" % version)
    entries = [(rel, read(os.path.join(src, rel)), 0o755 if rel == "sos-adapter" else 0o644) for rel in CLI_FILES]
    os.makedirs(out, exist_ok=True)
    top = "sos-adapter-" + version
    digest = tarball(os.path.join(out, top + ".tar.gz"), top, entries)
    sums(out)
    return os.path.join(out, top + ".tar.gz"), digest


def adapter(src, name, out, cli_path=None, check=True):
    if not re.match(r"^[a-z][a-z0-9-]{0,63}$", name):
        raise SystemExit("not a package name: " + name)
    module = cli_module(cli_path)
    text = read(os.path.join(src, "adapter.yaml")).decode()
    if check:
        data = module.check_adapter_semantics(module.load_manifest(text, module.ADAPTER_SCHEMA, "adapter.yaml"),
                                              "adapter.yaml")
    else:                                   # the tests' broken packages
        data = module.yaml_load(text)
    entries = [("adapter.yaml", text.encode(), 0o644)]
    for item in data["files"]:
        entries.append((item["path"], read(os.path.join(src, item["path"])), int(item.get("mode", "0644"), 8)))
    os.makedirs(out, exist_ok=True)
    top = "%s-%s" % (name, data["version"])
    digest = tarball(os.path.join(out, top + ".tar.gz"), top, entries)
    sums(out)
    return os.path.join(out, top + ".tar.gz"), digest


def main(argv):
    if argv[:1] == ["cli"] and len(argv) == 2:
        path, digest = cli(HERE, argv[1])
    elif argv[:1] == ["adapter"] and len(argv) == 4:
        path, digest = adapter(argv[1], argv[2], argv[3])
    else:
        raise SystemExit(__doc__)
    print("%s %s" % (digest, path))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
