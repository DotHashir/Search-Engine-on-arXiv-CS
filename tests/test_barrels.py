"""Unit tests for size-balanced BarrelIndex (src/barrels.py)."""

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.barrels import BarrelIndex, compute_boundaries
from src.doc_index import DocumentIndex
from src.forward_index import ForwardIndex
from src.inverted_index import InvertedIndex
from src.lexicon import Lexicon
from src.tokenizer import tokenize_document


SAMPLE_DOCS = [
    {
        "id": "2501.00001",
        "title": "Graph Neural Networks for Molecular Modeling",
        "authors": "Alice Smith",
        "abstract": (
            "We propose a message passing graph neural network architecture for predicting "
            "molecular properties across large chemical benchmarks with high accuracy."
        ),
        "categories": "cs.LG cs.AI",
        "versions": [{"version": "v1", "created": "Mon, 6 Jan 2025 10:00:00 GMT"}],
        "update_date": "2025-01-06",
    },
    {
        "id": "2501.00002",
        "title": "Reinforcement Learning for Legged Robots",
        "authors": "Bob Jones",
        "abstract": (
            "Quadruped robots learn agile locomotion policies through sim-to-real reinforcement "
            "learning with domain randomization and curriculum rewards."
        ),
        "categories": "cs.RO cs.LG",
        "versions": [{"version": "v1", "created": "Tue, 7 Jan 2025 10:00:00 GMT"}],
        "update_date": "2025-01-07",
    },
    {
        "id": "2501.00003",
        "title": "Efficient Inverted Index Compression",
        "authors": "Carol Lee",
        "abstract": (
            "Modern search engines store posting lists in size-balanced barrels so that neural "
            "and lexical retrieval stay fast under tight memory budgets."
        ),
        "categories": "cs.IR cs.DS",
        "versions": [{"version": "v1", "created": "Wed, 8 Jan 2025 10:00:00 GMT"}],
        "update_date": "2025-01-08",
    },
    {
        "id": "2501.00004",
        "title": "Quantum Error Correction with Surface Codes",
        "authors": "David Kim",
        "abstract": (
            "Fault-tolerant quantum computation relies on decoding syndrome graphs quickly "
            "using minimum-weight matching and neural network decoders."
        ),
        "categories": "cs.ET cs.DS",
        "versions": [{"version": "v1", "created": "Thu, 9 Jan 2025 10:00:00 GMT"}],
        "update_date": "2025-01-09",
    },
    {
        "id": "2501.00005",
        "title": "Neural Machine Translation at Scale",
        "authors": "Eva Chen",
        "abstract": (
            "We study sequence-to-sequence neural networks for multilingual translation and "
            "evaluate latency and throughput on distributed clusters."
        ),
        "categories": "cs.CL cs.DC",
        "versions": [{"version": "v1", "created": "Fri, 10 Jan 2025 10:00:00 GMT"}],
        "update_date": "2025-01-10",
    },
]


class TestComputeBoundaries(unittest.TestCase):
    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            compute_boundaries([], 4)

    def test_single_barrel(self):
        self.assertEqual(compute_boundaries([10, 20, 30], 1), [0])

    def test_balanced_partition(self):
        boundaries = compute_boundaries([10, 10, 10, 10, 10, 10], 3)
        self.assertEqual(boundaries[0], 0)
        self.assertEqual(len(boundaries), 3)
        self.assertEqual(boundaries, sorted(set(boundaries)))

    def test_more_barrels_than_words_clamps(self):
        boundaries = compute_boundaries([5, 5, 5], 10)
        self.assertEqual(boundaries, [0, 1, 2])


class TestBarrelIndex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.index_dir = Path(self.tmp.name) / "index"
        self.index_dir.mkdir()
        self.dataset = Path(self.tmp.name) / "corpus.jsonl"
        with open(self.dataset, "w", encoding="utf-8") as f:
            for doc in SAMPLE_DOCS:
                f.write(json.dumps(doc) + "\n")

        self.doc_index = DocumentIndex(str(self.index_dir))
        self.doc_index.build_from_jsonl(str(self.dataset))
        self.lexicon = Lexicon(str(self.index_dir))
        self.lexicon.build_from_doc_info(str(self.index_dir / "doc_info.jsonl"), include_authors=True)
        self.forward = ForwardIndex(str(self.index_dir))
        self.forward.build_from_doc_info(str(self.index_dir / "doc_info.jsonl"), self.lexicon)
        self.inverted = InvertedIndex(str(self.index_dir))
        self.inverted.build_from_forward_index(self.forward, vocab_size=len(self.lexicon), num_passes=1)

        self.barrels = BarrelIndex(str(self.index_dir), max_cached_barrels=2)
        self.stats = self.barrels.build_from_inverted_index(self.inverted, num_barrels=4, build_short=True)

    def tearDown(self):
        self.barrels.close()
        self.inverted.close()
        self.doc_index.close()
        self.tmp.cleanup()

    def test_exact_equality_with_inverted_index(self):
        self.assertEqual(self.stats["vocab_size"], len(self.lexicon))
        self.assertGreaterEqual(self.barrels.num_barrels, 2)
        for wid in range(len(self.lexicon)):
            self.assertEqual(self.barrels.get_posting_tuples(wid), self.inverted.get_posting_tuples(wid))
            self.assertEqual(self.barrels.get_postings(wid), self.inverted.get_postings(wid))
            self.assertEqual(self.barrels.get_doc_freq(wid), len(self.inverted.get_posting_tuples(wid)))

    def test_short_barrels_contain_only_title_hits(self):
        neural_id = self.lexicon.get_word_id("neural")
        self.assertIsNotNone(neural_id)
        full = self.barrels.get_posting_tuples(neural_id, short_only=False)
        short = self.barrels.get_posting_tuples(neural_id, short_only=True)
        expected_short = [t for t in full if t[2] > 0]
        self.assertEqual(short, expected_short)
        # "neural" appears in abstracts of docs 2 & 3, but only in titles of docs 0 & 4
        self.assertLess(len(short), len(full))
        self.assertEqual(self.barrels.get_doc_freq(neural_id, short_only=True), len(short))

    def test_lru_cache_bound(self):
        for wid in range(len(self.lexicon)):
            self.barrels.get_posting_tuples(wid)
            self.assertLessEqual(len(self.barrels._cache), self.barrels.max_cached_barrels)

    def test_find_matching_docs_short_and_fallback(self):
        neural_id = self.lexicon.get_word_id("neural")
        graph_id = self.lexicon.get_word_id("graph")
        # Both appear in doc 0's title -> short barrels satisfy min_results=1
        docs, source = self.barrels.find_matching_docs([neural_id, graph_id], short_first=True, min_results=1)
        self.assertEqual(docs, [0])
        self.assertEqual(source, "short")

        # Asking for more matches than short barrels have falls back to full barrels
        docs_full, source_full = self.barrels.find_matching_docs([neural_id, graph_id], short_first=True, min_results=5)
        self.assertEqual(docs_full, [0])
        self.assertEqual(source_full, "full")

    def test_dynamic_add_merge_and_persistence(self):
        new_doc = {
            "id": "local-99999",
            "title": "Hyperbolic Neural Embeddings for Xylophone Acoustics",
            "authors": "Frank Miller",
            "abstract": (
                "We introduce hyperbolic neural geometry for modeling xylophone acoustic "
                "spectra with compact representations and fast retrieval."
            ),
            "categories": "cs.SD cs.LG",
            "versions": [{"version": "v1", "created": "Sat, 11 Jan 2025 10:00:00 GMT"}],
            "update_date": "2025-01-11",
        }
        doc_id = self.doc_index.add_document(new_doc)
        tokens = tokenize_document(new_doc["title"], new_doc["abstract"], new_doc["authors"])
        self.lexicon.update_from_tokens(tokens)
        forward_terms = self.forward.add_document(doc_id, tokens, self.lexicon)
        self.lexicon.save()
        self.barrels.add_document(doc_id, forward_terms)

        xylo_id = self.lexicon.get_word_id("xylophone")
        neural_id = self.lexicon.get_word_id("neural")
        self.assertIsNotNone(xylo_id)
        self.assertGreater(self.barrels.delta_posting_count(), 0)

        # Immediately visible before merge (both full and short)
        self.assertEqual([t[0] for t in self.barrels.get_posting_tuples(xylo_id)], [doc_id])
        self.assertEqual([t[0] for t in self.barrels.get_posting_tuples(xylo_id, short_only=True)], [doc_id])
        self.assertIn(doc_id, [t[0] for t in self.barrels.get_posting_tuples(neural_id)])

        # Merge delta into barrels
        merge_stats = self.barrels.merge_delta()
        self.assertGreater(merge_stats["postings_merged"], 0)
        self.assertEqual(self.barrels.delta_posting_count(), 0)
        self.assertFalse(self.barrels.delta_path.exists())

        # Reopen from disk and verify persistence
        reopened = BarrelIndex(str(self.index_dir), max_cached_barrels=2)
        try:
            self.assertEqual([t[0] for t in reopened.get_posting_tuples(xylo_id)], [doc_id])
            self.assertEqual([t[0] for t in reopened.get_posting_tuples(xylo_id, short_only=True)], [doc_id])
            self.assertIn(doc_id, [t[0] for t in reopened.get_posting_tuples(neural_id)])
        finally:
            reopened.close()

    def test_concurrent_reads_during_merge(self):
        new_doc = {
            "id": "local-88888",
            "title": "Concurrent Barrel Merge Verification",
            "authors": "Grace Hopper",
            "abstract": (
                "Readers continue querying neural networks and graph algorithms concurrently "
                "while background barrel merges swap updated files safely."
            ),
            "categories": "cs.DC cs.IR",
            "versions": [{"version": "v1", "created": "Sun, 12 Jan 2025 10:00:00 GMT"}],
            "update_date": "2025-01-12",
        }
        doc_id = self.doc_index.add_document(new_doc)
        tokens = tokenize_document(new_doc["title"], new_doc["abstract"], new_doc["authors"])
        self.lexicon.update_from_tokens(tokens)
        forward_terms = self.forward.add_document(doc_id, tokens, self.lexicon)
        self.barrels.add_document(doc_id, forward_terms)

        neural_id = self.lexicon.get_word_id("neural")
        errors = []
        stop = threading.Event()

        def reader():
            try:
                while not stop.is_set():
                    docs = [t[0] for t in self.barrels.get_posting_tuples(neural_id)]
                    if doc_id not in docs:
                        errors.append(f"missing doc_id {doc_id} in {docs}")
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=reader) for _ in range(4)]
        for t in threads:
            t.start()
        try:
            self.barrels.merge_delta()
        finally:
            stop.set()
            for t in threads:
                t.join()

        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
