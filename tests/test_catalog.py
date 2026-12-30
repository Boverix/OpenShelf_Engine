import contextlib
import io
import unittest

from openshelf import jobs
from openshelf.catalog import inspector
from openshelf.cli import main
from openshelf.errors import OpenShelfError
from openshelf.metadata import deduplicate
from openshelf.search import Query, document, search

from .support import EngineCase, works

ISBN = "9780306406157"


class DedupAndSearchTests(EngineCase):
    def custom(self, name, **fields):
        return self.load("custom", self.write(name, [{"id": name, **fields}]))

    def test_doi_merges_across_sources_keeping_both_records(self):
        self.load("crossref", self.write("c.jsonl", [{"DOI": "10.1000/X", "title": ["Shared work"]}]))
        self.load("openalex", self.write("o.jsonl", [
            {"id": "https://openalex.org/W1", "doi": "https://doi.org/10.1000/x", "title": "Shared Work",
             "publication_year": 2020, "abstract_inverted_index": {"hello": [0], "world": [1]}}]))
        self.assertEqual(self.count("documents"), 1)
        detail = document(self.conn, 1)
        self.assertEqual([r["source"] for r in detail["records"]], ["crossref", "openalex"])
        self.assertEqual((detail["title"], detail["year"], detail["abstract"]),
                         ("Shared work", 2020, "hello world"))
        self.assertEqual(detail["records"][0]["original"]["DOI"], "10.1000/X")

    def test_isbn_translation_is_not_merged(self):
        self.custom("a.jsonl", title="The Book", isbn=ISBN, language="en")
        self.custom("b.jsonl", title="The Book", isbn=ISBN, language="it")
        self.assertEqual(self.count("documents"), 2)
        self.assertEqual(deduplicate.pending(self.conn)[0]["reason"], "same ISBN, different language")

    def test_isbn_chapters_are_not_merged(self):
        self.custom("a.jsonl", title="Chapter one", isbn=ISBN)
        self.custom("b.jsonl", title="Chapter two", isbn=ISBN)
        self.assertEqual(self.count("documents"), 2)

    def test_title_match_is_only_a_candidate_then_merge(self):
        for name in ("a.jsonl", "b.jsonl"):
            self.custom(name, title="Same Title", author="Jane Roe", year=1999)
        self.assertEqual(self.count("documents"), 2)
        candidate = deduplicate.pending(self.conn)[0]
        deduplicate.merge(self.conn, candidate["id"])
        self.assertEqual((self.count("documents"), self.count("source_records"), self.count("merge_history")),
                         (1, 2, 1))
        self.assertEqual(self.count("documents", "search @@ to_tsquery('simple', 'title')"), 1)
        with self.assertRaises(OpenShelfError):
            deduplicate.reject(self.conn, candidate["id"])

    def test_search_filters(self):
        self.load("crossref", self.write("w.jsonl", works(30)))
        self.custom("d.jsonl", title="Distributed Systèmes", author="Leslie L", publisher="MIT Press",
                    isbn=ISBN, language="fre", year=1984)

        def total(**query):
            return search(self.conn, Query(**query))["total"]

        self.assertEqual(total(text="distrib system"), 1)
        self.assertEqual(total(title="Synthetic"), 30)
        self.assertEqual(total(author="writer3"), 4)
        self.assertEqual(total(doi="10.1234/W5"), 1)
        self.assertEqual(total(isbn="0-306-40615-2"), 1)
        self.assertEqual(total(publisher="mit", language="fr", year_from=1980, year_to=1990), 1)
        self.assertEqual(total(title="synthetic", source="custom"), 0)
        self.assertEqual(total(text='"; DROP TABLE documents; -- OR NEAR('), 0)
        self.assertEqual(search(self.conn, Query(doc_type="article"), limit=5)["total"], 30)
        with self.assertRaises(OpenShelfError):
            total(text="***")


class AdapterTests(EngineCase):
    def test_gutenberg(self):
        path = self.write("pg.csv", [
            "Text#,Type,Issued,Title,Language,Authors,Subjects,LoCC,Bookshelves\n",
            '84,Text,1993-10-01,Frankenstein,en,"Shelley, Mary Wollstonecraft, 1797-1851",,,\n'])
        result = inspector.inspect_file(self.config, "gutenberg", path)
        self.assertEqual((result["usable"], self.count("documents")), (1, 0))
        self.load("gutenberg", path)
        self.assertEqual(self.count("documents", "authors_text = 'Mary Wollstonecraft Shelley' AND year IS NULL"), 1)

    def test_dates_as_real_servers_send_them(self):
        path = self.write("pg.csv", [
            "Text#,Type,Title,Language,Authors\n",
            '1,Text,A,en,"Nennius, active 796; Gan, Bao, active 317-322; Plato, 428? BCE-348? BCE; Payne, Henry, active 1672-1710, -1710?"\n'])
        self.load("gutenberg", path)
        self.assertEqual(self.count("documents", "authors_text = 'Nennius; Bao Gan; Plato; Henry Payne'"), 1)
        rows = [{"id": "2110.14689", "title": "New id", "created": "2026-12-25"},
                {"id": "math/9901001", "title": "Old id"}]
        self.load("arxiv", self.write("a.jsonl", rows))
        self.assertEqual(self.count("documents", "year IN (1999, 2021)"), 2)

    def test_iacr_import_and_annas_archive_uses_dedicated_fetch(self):
        iacr = self.write("i.jsonl", [{"id": "2023/123", "title": "Lattices", "authors": ["A B"]}])
        self.assertEqual(self.load("iacr", iacr)["imported"], 1)
        aa = self.write("aa.jsonl", [{"aacid": "x1", "metadata": {"title": "Nested", "extension": "epub"}}])
        result = self.load("annas-archive", aa)
        self.assertEqual(result["status"], jobs.FAILED)
        self.assertIn("catalog fetch annas-archive", result["message"])
        self.assertEqual(self.count("documents"), 1)


class LinkTests(EngineCase):
    def test_openalex_links_need_a_fetched_dataset(self):
        work = {"id": "W1", "title": "Some book",
                "open_access": {"is_oa": True, "oa_url": "https://files.example/book.pdf"}}
        self.load("openalex", self.write("x.jsonl", [work]))
        links = lambda: search(self.conn, Query(title="book"))["results"][0]["links"]
        self.assertEqual(links(), [])
        self.conn.execute("UPDATE datasets SET fetched = 1")  # as fetch registers it
        self.assertEqual([l["url"] for l in links()], ["https://files.example/book.pdf"])

    def test_links_come_only_from_legitimate_sources(self):
        work = {"key": "/works/OL1W", "title": "Linked Book", "isbn": [ISBN], "ebook_access": "public"}
        self.load("openlibrary", self.write("o.jsonl", [work]))
        export = {"id": "x", "title": "Exported Only", "url": "https://pirate.invalid/x", "md5": "a" * 32}
        self.load("zlibrary", self.write("z.jsonl", [export]))
        self.load("arxiv", self.write("a.jsonl", [{"id": "2101.00001", "title": "Preprint"}]))
        self.load("openalex", self.write("oa.jsonl", [{
            "id": "W1", "title": "Open article", "doi": "10.1000/y",
            "open_access": {"is_oa": True, "oa_url": "javascript:alert(1)"}}]))

        def links(text):
            return [(l["access"], l["url"]) for l in search(self.conn, Query(title=text))["results"][0]["links"]]

        self.assertEqual(links("linked"), [("free", "https://openlibrary.org/works/OL1W")])
        self.assertEqual(links("exported"), [])
        self.assertEqual(links("preprint"), [("free", "https://arxiv.org/abs/2101.00001")])
        self.assertEqual(links("open article"), [("info", "https://doi.org/10.1000/y")])


class CliTests(EngineCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--config", str(self.dir / "config.yaml"), *argv])
        return code, out.getvalue() + err.getvalue()

    def test_workflow(self):
        path = str(self.write("w.jsonl", works(25)))
        for argv in (("catalog", "register", "crossref", path), ("catalog", "import", "crossref"),
                     ("catalog", "verify", "crossref"), ("search", "synthetic"), ("status",),
                     ("catalog", "list"), ("catalog", "manifest"), ("catalog", "inspect", "crossref"),
                     ("jobs", "list"), ("jobs", "status", "1"), ("show", "1"), ("duplicates", "list"),
                     ("database", "check"), ("database", "backup", "copy.db")):
            code, output = self.run_cli(*argv)
            self.assertEqual(code, 0, f"{argv}: {output}")
        self.assertTrue((self.dir / "copy.db").is_file())
        self.assertEqual(self.run_cli("database", "backup", "copy.db")[0], 1)
        self.assertEqual(self.run_cli("catalog", "pause", "1")[0], 2)
        self.assertEqual(self.run_cli("catalog", "import", "nope")[0], 2)
        self.assertEqual(jobs.get(self.conn, 1)["status"], jobs.COMPLETED)


if __name__ == "__main__":
    unittest.main()
