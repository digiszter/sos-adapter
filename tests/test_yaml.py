"""The strict YAML subset: what the manifests use parses as YAML does, anything else is refused."""

import unittest

from fakes import cli


class Parses(unittest.TestCase):
    def test_the_manifest_shapes(self):
        text = """---
# a comment
schema: sos-adapter/deployment/v1   # a trailing comment
host: host-1
empty: {}
none: []
cli:
  repository: digiszter/sos-adapter
  version: 0.1.0
items:
  - path: bin/a
    mode: "0755"
  - path: 'it''s'
  - plain
flow: ["{release}/bin/x", --version, 3, true]
nested:
- a: 1
  b: [1, 2]
count: 12
negative: -3
flag: false
nothing: null
quoted: "a \\"q\\" \\\\ b"
url: https://example.org/a#b
"""
        self.assertEqual(cli.yaml_load(text), {
            "schema": "sos-adapter/deployment/v1", "host": "host-1", "empty": {}, "none": [],
            "cli": {"repository": "digiszter/sos-adapter", "version": "0.1.0"},
            "items": [{"path": "bin/a", "mode": "0755"}, {"path": "it's"}, "plain"],
            "flow": ["{release}/bin/x", "--version", 3, True],
            "nested": [{"a": 1, "b": [1, 2]}],
            "count": 12, "negative": -3, "flag": False, "nothing": None, "quoted": 'a "q" \\ b',
            "url": "https://example.org/a#b"})

    def test_an_empty_key_is_null(self):
        self.assertEqual(cli.yaml_load("a:\nb: 1\n"), {"a": None, "b": 1})


class Refuses(unittest.TestCase):
    CASES = {
        "a tab": "a:\n\tb: 1\n",
        "a duplicate key": "a: 1\na: 2\n",
        "an anchor": "a: &x 1\nb: *x\n",
        "a tag": "a: !!str 1\n",
        "a block scalar": "a: |\n  text\n",
        "a flow mapping": "a: {b: 1}\n",
        "a second document": "a: 1\n---\nb: 2\n",
        "a directive": "%YAML 1.2\na: 1\n",
        "a float": "a: 1.5\n",
        "an octal-looking number": "a: 0755\n",
        "a hex number": "a: 0x1f\n",
        "a yes": "a: yes\n",
        "an on": "a: On\n",
        "a date": "a: 2026-11-30\n",
        "a sexagesimal": "a: 1:30\n",
        "a merge key": "a: <<\n",
        "bad indentation": "a:\n  b: 1\n c: 2\n",
        "an unterminated string": 'a: "x\n',
        "an unsupported escape": 'a: "\\n"\n',
        "text after a string": 'a: "x" y\n',
        "a value with a colon": "a: b: c\n",
        "an empty document": "# nothing\n",
        "an empty list item": "a:\n  -\n",
        "a carriage return": "a: 1\r\n",
        "a list item in a mapping": "a: 1\n- b\n",
        "too deep": "".join("%sk:\n" % ("  " * i) for i in range(12)) + "  " * 12 + "k: 1\n",
    }

    def test_refused(self):
        for name, text in self.CASES.items():
            with self.subTest(name):
                with self.assertRaises(cli.YamlError):
                    cli.yaml_load(text)

    def test_size(self):
        with self.assertRaises(cli.YamlError):
            cli.yaml_load("a: " + "x" * (cli.MAX_MANIFEST + 1))


class AgreesWithPyYAML(unittest.TestCase):
    """CI installs PyYAML (requirements-ci.txt): every committed manifest reads the same with both."""

    def test_committed_manifests(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")
        import glob
        import os
        from fakes import REPO
        paths = glob.glob(os.path.join(REPO, "examples", "**", "*.yaml"), recursive=True)
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path):
                with open(path) as handle:
                    text = handle.read()
                self.assertEqual(cli.yaml_load(text), yaml.safe_load(text))
        for text in Parses.test_the_manifest_shapes.__code__.co_consts:
            if isinstance(text, str) and text.startswith("---"):
                self.assertEqual(cli.yaml_load(text), yaml.safe_load(text))


if __name__ == "__main__":
    unittest.main()
