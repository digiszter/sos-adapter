"""The two schemas: the examples are valid, broken manifests are refused with a reason, and (in CI) the built-in
validator agrees with jsonschema on all of them."""

import copy
import glob
import json
import os
import unittest

from fakes import REPO, cli, read

ADAPTER = cli.yaml_load(read(os.path.join(REPO, "examples", "test-adapter", "adapter.yaml")))
DEPLOYMENT = {
    "schema": "sos-adapter/deployment/v1", "host": "lan-1",
    "cli": {"repository": "digiszter/sos-adapter", "version": "0.1.0", "digest": "sha256:" + "a" * 64},
    "instances": {"printers": {"adapter": "konica-minolta.print-counters", "binding": "print.counters/main",
                               "repository": "digiszter/adapter-konica-minolta", "version": "1.1.0",
                               "digest": "sha256:" + "b" * 64}},
}


def changed(base, path, value):
    data = copy.deepcopy(base)
    node = data
    for key in path[:-1]:
        node = node[key]
    if value is KeyError:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return data


BAD_ADAPTERS = {
    "no schema": (("schema",), KeyError),
    "an unknown key": (("extra",), 1),
    "a bad type id": (("adapter",), "Konica"),
    "a bad version": (("version",), "1.0"),
    "a leading zero": (("version",), "01.0.0"),
    "a path with ..": (("files", 0, "path"), "../cli/sos-adapter"),
    "an absolute path": (("files", 0, "path"), "/usr/local/sbin/sos-adapter"),
    "a hidden path": (("files", 0, "path"), "bin/.hidden"),
    "a setuid mode": (("files", 0, "mode"), "4755"),
    "a unit name with a slash": (("units", 0, "name"), "../x.service"),
    "a socket unit": (("units", 0, "name"), "run.socket"),
    "a bad env key": (("config", "required"), ["lower"]),
    "a state version of 0": (("state", "version"), 0),
    "a string state version": (("state", "version"), "1"),
    "a long stop timeout": (("state", "stop_timeout"), 7200),
    "a bad api version": (("compatibility", "api", 0, "version"), "1"),
    "no files": (("files",), []),
}
BAD_DEPLOYMENTS = {
    "an unknown key": (("extra",), 1),
    "a bad host": (("host",), "Lan_1"),
    "no cli": (("cli",), KeyError),
    "a bad digest": (("cli", "digest"), "sha256:abc"),
    "a sha1 digest": (("cli", "digest"), "sha1:" + "a" * 40),
    "a bad repository": (("cli", "repository"), "https://github.com/x/y"),
    "a bad instance id": (("instances", "Bad_Id"), DEPLOYMENT["instances"]["printers"]),
    "an instance without adapter": (("instances", "printers", "adapter"), KeyError),
    "a bad binding": (("instances", "printers", "binding"), "print.counters"),
    "an unknown instance key": (("instances", "printers", "host"), "x"),
}


class Schemas(unittest.TestCase):
    def schema(self, name):
        return cli.load_schema(name)

    def test_the_examples_are_valid(self):
        self.assertEqual(cli.schema_errors(ADAPTER, self.schema(cli.ADAPTER_SCHEMA)), [])
        self.assertEqual(cli.schema_errors(DEPLOYMENT, self.schema(cli.DEPLOYMENT_SCHEMA)), [])
        cli.check_adapter_semantics(copy.deepcopy(ADAPTER), "example")
        for path in glob.glob(os.path.join(REPO, "examples", "deployment", "hosts", "*.yaml")):
            cli.load_manifest(read(path), cli.DEPLOYMENT_SCHEMA, path)

    def test_bad_adapters(self):
        for name, (path, value) in BAD_ADAPTERS.items():
            with self.subTest(name):
                self.assertNotEqual(cli.schema_errors(changed(ADAPTER, path, value), self.schema(cli.ADAPTER_SCHEMA)), [])

    def test_bad_deployments(self):
        for name, (path, value) in BAD_DEPLOYMENTS.items():
            with self.subTest(name):
                self.assertNotEqual(cli.schema_errors(changed(DEPLOYMENT, path, value),
                                                      self.schema(cli.DEPLOYMENT_SCHEMA)), [])

    def test_semantics(self):
        cases = {
            "a unit file that is not listed": (("units", 0, "file"), "units/other.service"),
            "an example that is not listed": (("config", "example"), "env"),
            "a state it does not read": (("state", "reads"), [2]),
            "an empty cli range": (("compatibility", "cli", "below"), "0.1.0"),
            "a check of another program": (("check", "argv"), ["/bin/sh", "-c", "id"]),
            "a check of a data file": (("check", "argv"), ["{release}/config/env.example"]),
            "adapter.yaml listed": (("files", 0, "path"), "adapter.yaml"),
        }
        for name, (path, value) in cases.items():
            with self.subTest(name):
                with self.assertRaises(cli.Refused):
                    cli.check_adapter_semantics(changed(ADAPTER, path, value), name)

    def test_versions_are_refused_before_validation(self):
        text = read(os.path.join(REPO, "examples", "test-adapter", "adapter.yaml"))
        with self.assertRaisesRegex(cli.Refused, "is not supported by sos-adapter"):
            cli.load_manifest(text.replace("adapter/v1", "adapter/v2"), cli.ADAPTER_SCHEMA, "x")
        with self.assertRaisesRegex(cli.Refused, "is unknown"):
            cli.load_manifest(text.replace("sos-adapter/adapter/v1", "other"), cli.ADAPTER_SCHEMA, "x")
        with self.assertRaisesRegex(cli.Refused, "is unknown"):
            cli.load_manifest(text, cli.DEPLOYMENT_SCHEMA, "x")

    def test_agrees_with_jsonschema(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema is not installed")
        for name, base, bad in ((cli.ADAPTER_SCHEMA, ADAPTER, BAD_ADAPTERS), (cli.DEPLOYMENT_SCHEMA, DEPLOYMENT,
                                                                             BAD_DEPLOYMENTS)):
            schema = self.schema(name)
            jsonschema.Draft202012Validator.check_schema(schema)
            validator = jsonschema.Draft202012Validator(schema)
            self.assertTrue(validator.is_valid(base))
            for case, (path, value) in bad.items():
                with self.subTest(case):
                    self.assertFalse(validator.is_valid(changed(base, path, value)))

    def test_schema_files_are_json(self):
        for path in glob.glob(os.path.join(REPO, "schemas", "*.json")):
            json.loads(read(path))


if __name__ == "__main__":
    unittest.main()
