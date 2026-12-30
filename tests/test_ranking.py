import unittest
from unittest import mock

from openshelf.search import Query, search

from .support import EngineCase


class RankingTests(EngineCase):
    def setUp(self):
        super().setUp()
        records = [
            {"id": "mention", "title": "A companion to the novel", "abstract": "Frankenstein " * 8},
            {"id": "longer", "title": "Frankenstein and the science of the modern age"},
            {"id": "exact", "title": "Frankenstein", "author": "Mary Shelley"},
            {"id": "prefix", "title": "Frankensteinian ethics"},
            {"id": "apart", "title": "Climate policy and the change of seasons"},
            {"id": "phrase", "title": "Essays on climate change in coastal towns"},
        ]
        self.load("custom", self.write("r.jsonl", records))

    def titles(self, query, limit=20, offset=0):
        return [r["title"] for r in search(self.conn, query, limit, offset)["results"]]

    def test_exact_title_then_title_words_then_mentions(self):
        found = self.titles(Query(text="frankenstein"))
        self.assertEqual(found[0], "Frankenstein")
        self.assertEqual(found[1], "Frankenstein and the science of the modern age")
        self.assertEqual(found[-1], "A companion to the novel")

    def test_phrase_beats_scattered_words(self):
        self.assertEqual(self.titles(Query(text="climate change"))[0], "Essays on climate change in coastal towns")

    def test_author_and_title_filters(self):
        self.assertEqual(self.titles(Query(author="shelley")), ["Frankenstein"])
        self.assertEqual(self.titles(Query(title="frankenstein", author="mary")), ["Frankenstein"])

    def test_pages_neither_repeat_nor_skip_past_the_reranked_set(self):
        everything = self.titles(Query(text="frankenstein"))
        with mock.patch("openshelf.search.engine.RERANK", 2):
            pages = [t for offset in range(0, 4) for t in self.titles(Query(text="frankenstein"), 1, offset)]
            across = self.titles(Query(text="frankenstein"), 3, 1)
        self.assertEqual(sorted(pages), sorted(everything))
        self.assertEqual(across, pages[1:4])


if __name__ == "__main__":
    unittest.main()
