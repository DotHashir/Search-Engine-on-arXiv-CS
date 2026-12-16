"""
Tests for src/search.py (ranking) and src/semantic.py (query expansion).

A small temporary index is built from synthetic papers through the real pipeline
(DocumentIndex -> Lexicon -> ForwardIndex -> InvertedIndex -> BarrelIndex), so the tests do not
need the real index/ folder. Run with:  python -m unittest tests.test_search -v
"""

import json
import shutil
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

from src.doc_index import DocumentIndex
from src.lexicon import Lexicon
from src.forward_index import ForwardIndex
from src.inverted_index import InvertedIndex
from src.barrels import BarrelIndex
from src.search import SearchEngine, min_window, _clean_authors, _ARXIV_ID_RE
from src.semantic import SemanticExpander, EMBEDDINGS_FILE, VOCAB_FILE

FILLER = ("method approach results evaluation experiments dataset performance analysis framework "
          "model problem study proposed system").split()


def paper(pid, title, abstract, year=2020, cats="cs.LG", doi=None, versions=1, authors="Jane Doe"):
    created = [f"Mon, 1 Jun {year} 10:00:00 GMT"] * versions
    return {
        "id": pid, "title": title, "abstract": abstract, "authors": authors, "categories": cats,
        "doi": doi, "journal-ref": None,
        "versions": [{"version": f"v{i + 1}", "created": c} for i, c in enumerate(created)],
        "update_date": f"{year}-06-01",
    }


def filler(n, seed):
    rng = np.random.default_rng(seed)
    return " ".join(rng.choice(FILLER, size=n))


PAPERS = [
    # 0: query words in the TITLE
    paper("2401.00001", "Graph Neural Networks for Molecules", "We study molecules. " + filler(30, 0), 2024),
    # 1: "graph" only once in the abstract
    paper("1501.00002", "Sorting Algorithms Revisited", "A graph appears once here. " + filler(30, 1), 2015, "cs.DS"),
    # 2 and 3: same words, same length; 3 has "neural networks" adjacent, 2 has them far apart
    paper("2001.00003", "Study Two", "neural " + filler(25, 2) + " networks", 2020),
    paper("2001.00004", "Study Three", "neural networks " + filler(25, 2), 2020),
    # 4: only one of three query words; 5: all three
    paper("2101.00005", "Quantum Computing Basics", "quantum " + filler(30, 4), 2021, "quant-ph cs.ET"),
    paper("2101.00006", "Surface Codes", "quantum error correction " + filler(28, 5), 2021, "quant-ph cs.ET"),
    # 6: robotics, for category filter + category-match boost
    paper("1801.00007", "Robot Navigation with Maps", "robot navigation " + filler(30, 6), 2018, "cs.RO"),
    # 7: same as 6 but in cs.CV
    paper("1801.00008", "Navigation from Images", "robot navigation " + filler(30, 6), 2018, "cs.CV"),
    # 8: authors with LaTeX accents
    paper("1901.00009", "Accented Authors Paper", filler(30, 8), 2019, authors=r"Bj{\o}rk Hammer, Schr\"odinger"),
    # 9: the only paper with the word "chemistry" (semantic test: chemistry ~ molecules)
    paper("1901.00010", "Chemistry Notes", "chemistry " + filler(30, 9), 2019, "physics.chem-ph"),
]
PAPERS += [paper(f"1001.{i:05d}", f"Filler Paper {i}", f"graph {filler(30, 100 + i)}", 2010 + i % 10)
           for i in range(10, 40)]  # 30 filler docs containing "graph" once -> pagination


class SearchTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="test_search_"))
        jsonl = cls.tmp / "papers.jsonl"
        with open(jsonl, "w", encoding="utf-8") as f:
            for p in PAPERS:
                f.write(json.dumps(p) + "\n")
        d = str(cls.tmp)
        DocumentIndex(d).build_from_jsonl(str(jsonl))
        lex = Lexicon(d)
        vocab = lex.build_from_doc_info(f"{d}/doc_info.jsonl")
        fwd = ForwardIndex(d)
        fwd.build_from_doc_info(f"{d}/doc_info.jsonl", lex)
        InvertedIndex(d).build_from_forward_index(fwd, vocab_size=vocab)
        BarrelIndex(d).build_from_inverted_index(InvertedIndex(d), num_barrels=4)
        cls.engine = SearchEngine(d)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def ids(self, query, **kw):
        return [r["arxiv_id"] for r in self.engine.search(query, page_size=50, **kw)["results"]]


class TestRanking(SearchTestBase):
    def test_title_match_ranks_first(self):
        self.assertEqual(self.ids("graph")[0], "2401.00001")

    def test_single_word_finds_every_doc_containing_it(self):
        res = self.engine.search("graph", page_size=50)
        self.assertEqual(res["total"], 32)  # doc 0, doc 1 and 30 fillers

    def test_coverage_prefers_all_words(self):
        ids = self.ids("quantum error correction")
        self.assertLess(ids.index("2101.00006"), ids.index("2101.00005"))

    def test_proximity_prefers_adjacent_words(self):
        ids = self.ids("neural networks")
        self.assertLess(ids.index("2001.00004"), ids.index("2001.00003"))

    def test_category_match_boost(self):
        ids = self.ids("robot navigation")  # query words map to cs.RO
        self.assertLess(ids.index("1801.00007"), ids.index("1801.00008"))

    def test_scores_are_sorted(self):
        scores = [r["score"] for r in self.engine.search("graph", page_size=50)["results"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_stopwords_ignored_and_unknown_reported(self):
        res = self.engine.search("the graph of zzzunknownword")
        self.assertEqual(res["terms"], ["graph"])
        self.assertEqual(res["unknown_terms"], ["zzzunknownword"])

    def test_only_unknown_words_returns_empty(self):
        res = self.engine.search("qwertyuiop asdfghjkl")
        self.assertEqual((res["total"], res["results"]), (0, []))

    def test_case_insensitive(self):
        self.assertEqual(self.ids("GRAPH"), self.ids("graph"))


class TestPaginationAndFilters(SearchTestBase):
    def test_pages_do_not_overlap_and_cover_everything(self):
        seen = []
        for page in range(1, 5):
            res = self.engine.search("graph", page=page, page_size=10)
            seen += [r["doc_id"] for r in res["results"]]
        self.assertEqual(len(seen), 32)
        self.assertEqual(len(set(seen)), 32)
        self.assertEqual(self.engine.search("graph", page_size=10)["total_pages"], 4)

    def test_page_past_the_end_is_empty(self):
        self.assertEqual(self.engine.search("graph", page=99)["results"], [])

    def test_year_filter(self):
        res = self.engine.search("graph", page_size=50, year_from=2015, year_to=2019)
        self.assertTrue(res["results"])
        self.assertTrue(all(2015 <= r["year"] <= 2019 for r in res["results"]))

    def test_category_filter(self):
        self.assertEqual(self.ids("robot navigation", category="cs.RO"), ["1801.00007"])

    def test_unknown_category_returns_nothing(self):
        self.assertEqual(self.engine.search("graph", category="cs.XX")["total"], 0)


class TestResults(SearchTestBase):
    def test_result_shape(self):
        r = self.engine.search("graph")["results"][0]
        for key in ("doc_id", "arxiv_id", "title", "authors", "abstract_snippet", "categories",
                    "year", "score", "url", "doi", "journal_ref"):
            self.assertIn(key, r)
        self.assertEqual(r["url"], "https://arxiv.org/abs/2401.00001")
        self.assertEqual(r["year"], 2024)

    def test_authors_latex_cleaned(self):
        r = self.engine.search("accented")["results"][0]
        self.assertEqual(r["authors"], "Bjork Hammer, Schrodinger")

    def test_cached_query_is_identical(self):
        a = self.engine.search("graph", page=2)
        b = self.engine.search("graph", page=2)
        self.assertEqual(a["results"], b["results"])

    def test_speed_limits(self):
        for q, limit in (("graph", 500), ("graph neural networks quantum robot", 1500)):
            self.engine._cache.clear()
            t0 = time.perf_counter()
            self.engine.search(q)
            self.assertLess((time.perf_counter() - t0) * 1000, limit)


class TestHelpers(unittest.TestCase):
    def test_min_window(self):
        self.assertEqual(min_window([[5], [6]]), 2)
        self.assertEqual(min_window([[1, 10], [3, 20], [15]]), 11)  # best window is 10, 15, 20
        self.assertEqual(min_window([[4]]), 1)
        self.assertEqual(min_window([]), 0)

    def test_arxiv_id_pattern(self):
        for good in ("2503.16286", "1001.1234v2", "cs/0102003", "math.CO/0102003"):
            self.assertTrue(_ARXIV_ID_RE.match(good), good)
        self.assertFalse(_ARXIV_ID_RE.match("local-1765-1"))

    def test_clean_authors(self):
        self.assertEqual(_clean_authors(r"Erd\H{o}s and Andr\'e"), "Erdos and Andre")


class TestSemantic(SearchTestBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Tiny hand-made embeddings: "molecules" is close to "chemistry"; everything else is random.
        lex = cls.engine.lexicon
        rng = np.random.default_rng(0)
        words = [w for w in lex.id_to_word if len(w) >= 3]
        vecs = {w: rng.normal(size=20) for w in words}
        base = rng.normal(size=20)
        vecs["molecules"] = base + 0.05 * rng.normal(size=20)
        vecs["chemistry"] = base + 0.05 * rng.normal(size=20)
        mat = np.vstack([vecs[w] / np.linalg.norm(vecs[w]) for w in words]).astype(np.float16)
        np.save(cls.tmp / EMBEDDINGS_FILE, mat)
        with open(cls.tmp / VOCAB_FILE, "w", encoding="utf-8") as f:
            json.dump(words, f)

    def test_expander_finds_close_word(self):
        exp = SemanticExpander(str(self.tmp), lexicon=None)
        self.assertIn("molecules", exp.expand(["chemistry"]))

    def test_expansion_weights_below_one(self):
        exp = SemanticExpander(str(self.tmp), lexicon=None)
        self.assertTrue(all(0 < w < 1 for w in exp.expand(["chemistry"]).values()))

    def test_semantic_search_finds_synonym_only_document(self):
        # In this tiny corpus every word is rare, so allow expansions with df >= 1 (default is 3)
        with mock.patch("src.semantic.MIN_DF", 1):
            engine = SearchEngine(str(self.tmp))  # auto-loads the embeddings
        self.assertIsNotNone(engine.expander)
        plain = [r["arxiv_id"] for r in engine.search("chemistry")["results"]]
        semantic = engine.search("chemistry", semantic=True)
        sem_ids = [r["arxiv_id"] for r in semantic["results"]]
        self.assertEqual(plain, ["1901.00010"])            # only the paper containing the word
        self.assertIn("molecules", semantic["expanded_terms"])
        self.assertIn("2401.00001", sem_ids)                # found through the synonym
        self.assertEqual(sem_ids[0], "1901.00010")          # typed word still ranks first


if __name__ == "__main__":
    unittest.main()
