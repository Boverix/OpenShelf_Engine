import unittest
from pathlib import Path

from openshelf.config import load_config, parse_simple_yaml
from openshelf.errors import OpenShelfError
from openshelf.metadata import identifiers, normalize


class NormalizeTests(unittest.TestCase):
    def test_doi(self):
        self.assertEqual(identifiers.doi("https://doi.org/10.1000/ABC.1."), "10.1000/abc.1")
        self.assertEqual(identifiers.doi("doi: 10.1000/x"), "10.1000/x")
        self.assertIsNone(identifiers.doi("11.1000/x"))

    def test_isbn(self):
        self.assertEqual(identifiers.isbn13("0-306-40615-2"), "9780306406157")
        self.assertEqual(identifiers.isbn13("978-0-306-40615-7"), "9780306406157")
        self.assertIsNone(identifiers.isbn13("9780306406158"))

    def test_arxiv(self):
        self.assertEqual(identifiers.arxiv("arXiv:2101.00001v3"), "2101.00001")
        self.assertEqual(identifiers.arxiv("math.GT/0309136"), "math.gt/0309136")

    def test_text(self):
        self.assertEqual(normalize.key("  Über—Systems! "), "uber systems")
        self.assertEqual(normalize.display_name("Shelley, Mary"), "Mary Shelley")
        self.assertEqual(normalize.language("eng"), "en")
        self.assertEqual(normalize.year("2019-03-01"), 2019)


class YamlTests(unittest.TestCase):
    def test_nested_and_comments(self):
        data = parse_simple_yaml("# c\na:\n  b: 5  # five\n  c: 'x # y'\n  d: true\n")
        self.assertEqual(data, {"a": {"b": 5, "c": "x # y", "d": True}})

    def test_quoted_value_with_comment(self):
        data = parse_simple_yaml('a:\n  b: ""   # empty\n  c: "x # y"  # z\n')
        self.assertEqual(data, {"a": {"b": "", "c": "x # y"}})

    def test_shipped_configuration_loads(self):
        config = load_config(Path(__file__).resolve().parent.parent / "config.yaml")
        self.assertEqual(config.get("fetch", "contact"), "")

    def test_rejects_unsupported(self):
        for text in ("a:\n  - 1\n", "a: [1]\n", "  a: 1\n"):
            with self.assertRaises(OpenShelfError, msg=text):
                parse_simple_yaml(text)


if __name__ == "__main__":
    unittest.main()
