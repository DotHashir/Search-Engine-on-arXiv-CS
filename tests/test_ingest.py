"""
Tests for src/ingest.py (dynamic document addition).

Every test gets its own tiny temporary index built from ~20 synthetic papers through the real
pipeline (DocumentIndex -> Lexicon -> ForwardIndex -> InvertedIndex -> BarrelIndex), so nothing
touches the project's index/ folder. The temp directory is removed afterwards.

Run from the project root:
    python -m unittest tests.test_ingest -v
"""

import json
import random
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from src.autocomplete import AutocompleteTrie
from src.barrels import BarrelIndex
from src.doc_index import DocumentIndex
from src.forward_index import ForwardIndex
from src.ingest import DocumentIngestor
from src.inverted_index import InvertedIndex
from src.lexicon import Lexicon
from src.search import SearchEngine

POOL = ["graph", "neural", "network", "learning", "kernel", "tensor", "protocol", "compiler",
        "scheduling", "retrieval", "index", "ranking", "vision", "robot", "planning", "cache",
        "sorting", "hashing", "parsing", "routing", "latency", "gradient", "embedding", "cluster"]
NUM_BASE_DOCS = 20

# A valid abstract (>= 10 words) containing no pool words
ABSTRACT = ("this paper introduces a careful method with provable guarantees and reports "
            "experiments on several benchmark problems")


def make_corpus(n=NUM_BASE_DOCS, seed=5):
    rng = random.Random(seed)
    records = []
    for i in range(n):
        records.append({
            "id": f"syn-{i}",
            "title": " ".join(rng.sample(POOL, 4)),
            "abstract": " ".join(rng.choice(POOL) for _ in range(25)),
            "authors": "Author A, Author B",
            "categories": "cs.LG cs.AI",
            "versions": [{"version": "v1", "created": "Mon, 2 Mar 2020 10:00:00 GMT"}],
            "update_date": "2020-03-02",
        })
    return records


def drop_took_ms(result):
    return {k: v for k, v in result.items() if k != "took_ms"}


class IngestTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="test_ingest_"))
        self.addCleanup(shutil.rmtree, self.root, True)   # runs last (cleanups are LIFO)
        self.index_dir = self.root / "index"
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()

        # Real pipeline over the synthetic corpus
        src = self.inputs / "corpus.jsonl"
        src.write_text("\n".join(json.dumps(r) for r in make_corpus()) + "\n", encoding="utf-8")
        d = str(self.index_dir)
        self.doc_index = DocumentIndex(d)
        self.doc_index.build_from_jsonl(str(src))
        self.lexicon = Lexicon(d)
        self.lexicon.build_from_doc_info(str(self.doc_index.info_path))
        self.forward = ForwardIndex(d)
        self.forward.build_from_doc_info(str(self.doc_index.info_path), self.lexicon)
        self.inverted = InvertedIndex(d)
        self.inverted.build_from_forward_index(self.forward, vocab_size=len(self.lexicon))
        self.barrels = BarrelIndex(d)
        self.barrels.build_from_inverted_index(self.inverted, num_barrels=4)
        self.trie = AutocompleteTrie.from_lexicon(self.lexicon)

        self.ingestor = DocumentIngestor(self.doc_index, self.lexicon, self.forward, self.barrels, self.trie)
        self.engine = SearchEngine(d, lexicon=self.lexicon, doc_index=self.doc_index,
                                   barrels=self.barrels, forward_index=self.forward)

        def release_files():
            self.ingestor.close()
            self.doc_index.close()
            self.inverted.close()
            self.barrels.close()
        self.addCleanup(release_files)

    # ----------------------------- helpers --------------------------------- #
    def write(self, name, content, binary=False):
        path = self.inputs / name
        if binary:
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def record(self, title, **extra):
        return {"title": title, "abstract": ABSTRACT, "authors": "Test Author", "categories": "cs.IR", **extra}

    def assert_findable(self, doc_id, words):
        # The new document must be found through the barrels AND ranked first by the search engine.
        word_ids = [self.lexicon.get_word_id(w) for w in words]
        self.assertTrue(all(w is not None for w in word_ids), f"{words} missing from lexicon")
        docs, _ = self.barrels.find_matching_docs(word_ids, min_results=1)
        self.assertIn(doc_id, docs)
        result = self.engine.search(" ".join(words))
        self.assertGreaterEqual(result["total"], 1)
        self.assertEqual(result["results"][0]["doc_id"], doc_id)

    def assert_counts_in_sync(self, expected):
        self.assertEqual(self.doc_index.num_docs, expected)
        self.assertEqual(self.forward.num_docs, expected)

    def snapshot(self):
        # Everything a reader could observe: postings for every word + several search results.
        tuples = {wid: self.barrels.get_posting_tuples(wid) for wid in range(len(self.lexicon))}
        searches = {q: drop_took_ms(self.engine.search(q, page_size=50))
                    for q in ("graph", "neural network", "zorblax", "zorblax graph", "flurbonic kernel")}
        return tuples, searches


# --------------------------------------------------------------------------- #
class TestAddFormats(IngestTestCase):
    def test_base_index_is_consistent(self):
        self.assert_counts_in_sync(NUM_BASE_DOCS)

    def test_json_array(self):
        path = self.write("a.json", json.dumps([
            self.record("Zorblax Alpha Study", id="j-1"),
            self.record("Zorblax Beta Study", id="j-2", authors=["P One", "Q Two"]),
        ]))
        result = self.ingestor.add_json_file(path)
        self.assertEqual(result["doc_ids"], [NUM_BASE_DOCS, NUM_BASE_DOCS + 1])
        self.assertEqual(result["skipped_duplicates"], 0)
        self.assert_counts_in_sync(NUM_BASE_DOCS + 2)
        self.assert_findable(NUM_BASE_DOCS, ["alpha"])
        self.assert_findable(NUM_BASE_DOCS + 1, ["beta"])
        self.assertEqual(self.doc_index.get_document_info(NUM_BASE_DOCS + 1)["authors"], "P One, Q Two")

    def test_single_json_object(self):
        path = self.write("one.json", json.dumps(self.record("Zorblax Gamma Study", id="j-3")))
        result = self.ingestor.add_json_file(path)
        self.assertEqual(result["doc_ids"], [NUM_BASE_DOCS])
        self.assert_findable(NUM_BASE_DOCS, ["gamma"])

    def test_jsonl(self):
        lines = [json.dumps(self.record(f"Zorblax {name} Study", id=f"l-{name}"))
                 for name in ("Delta", "Epsilon", "Zeta")]
        path = self.write("many.jsonl", "\n".join(lines[:2]) + "\n\n" + lines[2] + "\n")  # blank line tolerated
        result = self.ingestor.add_json_file(path)
        self.assertEqual(len(result["doc_ids"]), 3)
        self.assert_findable(result["doc_ids"][0], ["delta"])
        self.assert_findable(result["doc_ids"][2], ["zeta"])

    def test_json_in_dataset_format_keeps_metadata(self):
        rec = self.record("Zorblax Eta Study", id="2401.00001", doi="10.1/xyz", **{"journal-ref": "J. Test 1"})
        rec["versions"] = [{"version": "v1", "created": "Tue, 2 Jan 2024 10:00:00 GMT"},
                           {"version": "v2", "created": "Wed, 3 Jan 2024 10:00:00 GMT"}]
        rec["update_date"] = "2024-01-03"
        doc_id = self.ingestor.add_json_file(self.write("meta.json", json.dumps([rec])))["doc_ids"][0]
        info = self.doc_index.get_document_info(doc_id)
        self.assertEqual((info["id"], info["doi"], info["journal-ref"]), ("2401.00001", "10.1/xyz", "J. Test 1"))
        meta = info["ranking_meta"]
        self.assertEqual((meta["num_versions"], meta["has_doi"], meta["has_journal_ref"]), (2, True, True))
        self.assertEqual(self.engine.search("eta")["results"][0]["year"], 2024)

    def test_missing_id_versions_and_update_date_are_filled_in(self):
        rec = self.record("Zorblax Theta Study")
        doc_id = self.ingestor.add_json_file(self.write("noid.json", json.dumps([rec])))["doc_ids"][0]
        info = self.doc_index.get_document_info(doc_id)
        self.assertRegex(info["id"], r"^local-\d+-\d+$")
        today = datetime.now(timezone.utc)
        self.assertEqual(info["update_date"], today.strftime("%Y-%m-%d"))
        self.assertEqual(self.engine.search("theta")["results"][0]["year"], today.year)  # recency works

    def test_generated_ids_are_unique(self):
        path = self.write("noids.json", json.dumps([self.record(f"Zorblax Item{i} Study") for i in range(5)]))
        doc_ids = self.ingestor.add_json_file(path)["doc_ids"]
        ids = {self.doc_index.get_document_info(d)["id"] for d in doc_ids}
        self.assertEqual(len(ids), 5)

    def test_text_file_utf8(self):
        path = self.write("p.txt", "\n  \nNaïve Schrödinger Zorblax Paper\n" + ABSTRACT + "\nSecond line of the abstract.\n")
        doc_id = self.ingestor.add_text_file(path)["doc_ids"][0]
        info = self.doc_index.get_document_info(doc_id)
        self.assertEqual(info["title"], "Naïve Schrödinger Zorblax Paper")
        self.assertIn("Second line", info["abstract"])
        self.assert_findable(doc_id, ["naive", "schrodinger"])  # accents folded like the tokenizer does

    def test_text_file_latin1(self):
        path = self.write("l1.txt", "Café Zorblax Models\n".encode("latin-1") + ABSTRACT.encode("latin-1"), binary=True)
        doc_id = self.ingestor.add_text_file(path)["doc_ids"][0]
        self.assertEqual(self.doc_index.get_document_info(doc_id)["title"], "Café Zorblax Models")
        self.assert_findable(doc_id, ["cafe"])

    def test_manual_entry(self):
        result = self.ingestor.add_manual("Zorblax Iota Study", ABSTRACT, authors="Ada L", categories="cs.IR cs.DB")
        doc_id = result["doc_ids"][0]
        self.assertEqual(doc_id, NUM_BASE_DOCS)
        info = self.doc_index.get_document_info(doc_id)
        self.assertEqual((info["authors"], info["categories"]), ("Ada L", "cs.IR cs.DB"))
        self.assert_findable(doc_id, ["iota"])
        self.assertEqual(self.engine.search("iota", category="cs.DB")["total"], 1)

    def test_manual_entry_defaults_to_cs_ir(self):
        doc_id = self.ingestor.add_manual("Zorblax Kappa Study", ABSTRACT)["doc_ids"][0]
        self.assertEqual(self.doc_index.get_document_info(doc_id)["categories"], "cs.IR")

    def test_new_document_is_found_with_old_words_too(self):
        doc_id = self.ingestor.add_manual("Zorblax Graph Study", ABSTRACT + " graph")["doc_ids"][0]
        self.assertIn(doc_id, [r["doc_id"] for r in self.engine.search("graph", page_size=100)["results"]])
        self.assertEqual(self.engine.search("zorblax graph")["results"][0]["doc_id"], doc_id)

    def test_lexicon_is_persisted(self):
        self.ingestor.add_manual("Zorblax Lambda Study", ABSTRACT)
        reloaded = Lexicon(str(self.index_dir))
        reloaded.load()
        self.assertIsNotNone(reloaded.get_word_id("lambda"))

    def test_delta_survives_restart(self):
        doc_id = self.ingestor.add_manual("Zorblax Mu Study", ABSTRACT)["doc_ids"][0]
        fresh = BarrelIndex(str(self.index_dir))
        wid = self.lexicon.get_word_id("mu")
        self.assertEqual([t[0] for t in fresh.get_posting_tuples(wid)], [doc_id])
        fresh.close()


# --------------------------------------------------------------------------- #
class TestAutocompleteUpdates(IngestTestCase):
    def test_new_words_appear_immediately(self):
        self.assertEqual(self.trie.suggest("zorb"), [])
        self.ingestor.add_manual("Zorblax Quokka Study", ABSTRACT)
        self.assertEqual(self.trie.suggest("zorb"), ["zorblax"])
        self.assertEqual(self.trie.suggest("quok"), ["quokka"])

    def test_df_reorders_suggestions(self):
        self.ingestor.add_manual("Quokka Study", ABSTRACT + " quokka")
        self.ingestor.add_manual("Quokka Quokkas Study", ABSTRACT)
        self.assertEqual(self.trie.suggest("quokk"), ["quokka", "quokkas"])   # df 2 vs 1
        self.ingestor.add_manual("Quokkas One", ABSTRACT)
        self.ingestor.add_manual("Quokkas Two", ABSTRACT)
        self.assertEqual(self.trie.suggest("quokk"), ["quokkas", "quokka"])   # df 3 vs 2

    def test_existing_words_track_the_lexicon_df(self):
        wid = self.lexicon.get_word_id("graph")
        before = self.lexicon.df[wid]
        self.ingestor.add_manual("Graph Zorblax", ABSTRACT + " graph")
        self.assertEqual(self.lexicon.df[wid], before + 1)
        self.assertEqual(self.trie._df["graph"], self.lexicon.df[wid])

    def test_works_without_a_trie(self):
        plain = DocumentIngestor(self.doc_index, self.lexicon, self.forward, self.barrels)
        doc_id = plain.add_manual("Zorblax Nu Study", ABSTRACT)["doc_ids"][0]
        self.assert_findable(doc_id, ["nu"])


# --------------------------------------------------------------------------- #
class TestDuplicates(IngestTestCase):
    def test_duplicate_manual_entry_is_skipped(self):
        first = self.ingestor.add_manual("Zorblax Xi Study", ABSTRACT, arxiv_id="dup-1")
        wid = self.lexicon.get_word_id("xi")
        df, total = self.lexicon.df[wid], self.lexicon.total_tokens
        postings = self.barrels.delta_posting_count()

        second = self.ingestor.add_manual("Zorblax Xi Study", ABSTRACT, arxiv_id="dup-1")
        self.assertEqual(first["doc_ids"], [NUM_BASE_DOCS])
        self.assertEqual((second["doc_ids"], second["skipped_duplicates"]), ([], 1))
        self.assert_counts_in_sync(NUM_BASE_DOCS + 1)
        # lexicon and postings untouched by the duplicate
        self.assertEqual((self.lexicon.df[wid], self.lexicon.total_tokens), (df, total))
        self.assertEqual(self.barrels.delta_posting_count(), postings)

    def test_duplicate_of_an_original_document(self):
        result = self.ingestor.add_manual("Zorblax Omicron Study", ABSTRACT, arxiv_id="syn-3")
        self.assertEqual((result["doc_ids"], result["skipped_duplicates"]), ([], 1))
        self.assertNotIn("omicron", self.lexicon)
        self.assert_counts_in_sync(NUM_BASE_DOCS)

    def test_duplicates_inside_one_file(self):
        path = self.write("dups.json", json.dumps([
            self.record("Zorblax Pi Study", id="p-1"),
            self.record("Zorblax Rho Study", id="p-1"),
            self.record("Zorblax Sigma Study", id="p-2"),
        ]))
        result = self.ingestor.add_json_file(path)
        self.assertEqual(result["doc_ids"], [NUM_BASE_DOCS, NUM_BASE_DOCS + 1])
        self.assertEqual(result["skipped_duplicates"], 1)
        self.assertNotIn("rho", self.lexicon)
        self.assert_counts_in_sync(NUM_BASE_DOCS + 2)

    def test_batch_of_only_duplicates_adds_nothing(self):
        path = self.write("alldup.json", json.dumps([self.record("Zorblax Tau Study", id="syn-1")]))
        result = self.ingestor.add_json_file(path)
        self.assertEqual((result["doc_ids"], result["skipped_duplicates"]), ([], 1))
        self.assert_counts_in_sync(NUM_BASE_DOCS)


# --------------------------------------------------------------------------- #
class TestValidation(IngestTestCase):
    def assert_nothing_added(self):
        self.assert_counts_in_sync(NUM_BASE_DOCS)
        self.assertEqual(self.barrels.delta_posting_count(), 0)

    def test_missing_title(self):
        with self.assertRaisesRegex(ValueError, "title is required"):
            self.ingestor.add_manual("   ", ABSTRACT)
        self.assert_nothing_added()

    def test_missing_abstract(self):
        with self.assertRaisesRegex(ValueError, "abstract is required"):
            self.ingestor.add_manual("A Title", "")
        self.assert_nothing_added()

    def test_short_abstract(self):
        with self.assertRaisesRegex(ValueError, "at least 10 words"):
            self.ingestor.add_manual("A Title", "only five words in here")
        self.assert_nothing_added()

    def test_abstract_of_exactly_ten_words_is_accepted(self):
        self.assertEqual(len(self.ingestor.add_manual("Zorblax Ten", " ".join(["word"] * 10))["doc_ids"]), 1)

    def test_text_file_without_abstract(self):
        with self.assertRaisesRegex(ValueError, "abstract is required"):
            self.ingestor.add_text_file(self.write("t.txt", "Only a title\n"))
        with self.assertRaisesRegex(ValueError, "empty"):
            self.ingestor.add_text_file(self.write("e.txt", " \n\n"))
        self.assert_nothing_added()

    def test_bad_record_names_its_number_and_adds_nothing(self):
        path = self.write("bad.json", json.dumps([
            self.record("Zorblax Good One", id="g-1"),
            {"title": "Broken record", "abstract": "too short"},
            self.record("Zorblax Good Two", id="g-2"),
        ]))
        with self.assertRaisesRegex(ValueError, "record 2.*at least 10 words"):
            self.ingestor.add_json_file(path)
        self.assert_nothing_added()          # the valid records of the file were not added either
        self.assertNotIn("good", self.lexicon)

    def test_record_without_title_in_a_file(self):
        path = self.write("nt.jsonl", json.dumps(self.record("ok title")) + "\n"
                          + json.dumps({"abstract": ABSTRACT}) + "\n")
        with self.assertRaisesRegex(ValueError, "record 2.*title is required"):
            self.ingestor.add_json_file(path)
        self.assert_nothing_added()

    def test_malformed_json(self):
        with self.assertRaisesRegex(ValueError, "not valid JSON"):
            self.ingestor.add_json_file(self.write("m.json", "[{\"title\": "))
        self.assert_nothing_added()

    def test_malformed_jsonl_names_the_line(self):
        path = self.write("m.jsonl", json.dumps(self.record("fine")) + "\n{not json}\n")
        with self.assertRaisesRegex(ValueError, "line 2"):
            self.ingestor.add_json_file(path)
        self.assert_nothing_added()

    def test_wrong_json_shapes(self):
        with self.assertRaisesRegex(ValueError, "record 2 is not a JSON object"):
            self.ingestor.add_json_file(self.write("s.json", json.dumps([self.record("x"), "oops"])))
        with self.assertRaisesRegex(ValueError, "no records"):
            self.ingestor.add_json_file(self.write("empty.json", "[]"))
        with self.assertRaisesRegex(ValueError, "array or object"):
            self.ingestor.add_json_file(self.write("n.json", "42"))
        self.assert_nothing_added()

    def test_unsupported_extension(self):
        with self.assertRaisesRegex(ValueError, r"\.json or \.jsonl"):
            self.ingestor.add_json_file(self.write("data.csv", "a,b"))

    def test_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            self.ingestor.add_json_file_async(self.inputs / "does_not_exist.json")
        with self.assertRaises(FileNotFoundError):
            self.ingestor.add_text_file_async(self.inputs / "does_not_exist.txt")

    def test_async_single_document_validation_raises_immediately(self):
        with self.assertRaisesRegex(ValueError, "title is required"):
            self.ingestor.add_manual_async("", ABSTRACT)
        with self.assertRaisesRegex(ValueError, "at least 10 words"):
            self.ingestor.add_text_file_async(self.write("short.txt", "Title\nshort abstract\n"))
        self.assert_nothing_added()

    def test_indexes_out_of_sync_are_refused(self):
        self.forward.num_docs -= 1
        try:
            with self.assertRaisesRegex(RuntimeError, "out of sync"):
                self.ingestor.add_manual("Zorblax Sync", ABSTRACT)
            self.assertEqual(self.doc_index.num_docs, NUM_BASE_DOCS)   # nothing was written
        finally:
            self.forward.num_docs += 1


# --------------------------------------------------------------------------- #
class TestAsync(IngestTestCase):
    def wait_until(self, predicate, timeout=10.0):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                self.fail("condition not reached in time")
            time.sleep(0.005)

    def test_status_flow_queued_running_done(self):
        with self.ingestor._ingest_lock:       # hold the pipeline lock so the worker has to wait
            first = self.ingestor.add_manual_async("Zorblax Upsilon Study", ABSTRACT)
            second = self.ingestor.add_manual_async("Zorblax Phi Study", ABSTRACT)
            self.wait_until(lambda: self.ingestor.get_job_status(first)["status"] == "running")
            running = self.ingestor.get_job_status(first)
            queued = self.ingestor.get_job_status(second)
            self.assertEqual(queued["status"], "queued")
            self.assertEqual((running["doc_ids"], running["error"]), ([], None))
            self.assertEqual(set(queued), {"status", "doc_ids", "skipped_duplicates", "took_ms", "error"})
            self.assert_counts_in_sync(NUM_BASE_DOCS)      # nothing indexed while the lock is held

        done1 = self.ingestor.wait_for_job(first)
        done2 = self.ingestor.wait_for_job(second)
        self.assertEqual((done1["status"], done1["doc_ids"], done1["error"]), ("done", [NUM_BASE_DOCS], None))
        self.assertEqual((done2["status"], done2["doc_ids"]), ("done", [NUM_BASE_DOCS + 1]))
        self.assertGreater(done1["took_ms"], 0)
        self.assert_findable(NUM_BASE_DOCS, ["upsilon"])
        self.assert_findable(NUM_BASE_DOCS + 1, ["phi"])

    def test_async_returns_immediately(self):
        with self.ingestor._ingest_lock:
            t0 = time.perf_counter()
            self.ingestor.add_manual_async("Zorblax Chi Study", ABSTRACT)
            self.assertLess(time.perf_counter() - t0, 0.5)

    def test_failed_job_reports_error_and_worker_survives(self):
        bad = self.write("bad.json", json.dumps([self.record("fine title"), {"title": "x", "abstract": "short"}]))
        job = self.ingestor.add_json_file_async(bad)
        status = self.ingestor.wait_for_job(job)
        self.assertEqual(status["status"], "failed")
        self.assertIn("record 2", status["error"])
        self.assertEqual(status["doc_ids"], [])
        self.assert_counts_in_sync(NUM_BASE_DOCS)

        ok = self.ingestor.wait_for_job(self.ingestor.add_manual_async("Zorblax Psi Study", ABSTRACT))
        self.assertEqual(ok["status"], "done")          # the worker kept going

    def test_async_json_and_text_files(self):
        j = self.ingestor.add_json_file_async(self.write("a.json", json.dumps([self.record("Zorblax Omega Study", id="o-1")])))
        t = self.ingestor.add_text_file_async(self.write("a.txt", "Zorblax Alef Study\n" + ABSTRACT))
        self.assertEqual(self.ingestor.wait_for_job(j)["status"], "done")
        self.assertEqual(self.ingestor.wait_for_job(t)["status"], "done")
        self.assert_counts_in_sync(NUM_BASE_DOCS + 2)
        self.assertEqual(self.engine.search("omega")["total"], 1)
        self.assertEqual(self.engine.search("alef")["total"], 1)

    def test_async_duplicates_are_reported(self):
        job = self.ingestor.add_manual_async("Zorblax Bet Study", ABSTRACT, arxiv_id="syn-0")
        status = self.ingestor.wait_for_job(job)
        self.assertEqual((status["status"], status["doc_ids"], status["skipped_duplicates"]), ("done", [], 1))

    def test_unknown_job_id(self):
        with self.assertRaises(KeyError):
            self.ingestor.get_job_status("job-does-not-exist")

    def test_status_is_a_copy(self):
        job = self.ingestor.add_manual_async("Zorblax Gimel Study", ABSTRACT)
        status = self.ingestor.wait_for_job(job)
        status["doc_ids"].append(999)
        self.assertEqual(self.ingestor.get_job_status(job)["doc_ids"], [NUM_BASE_DOCS])

    def test_jobs_never_interleave_doc_ids(self):
        jobs = [self.ingestor.add_manual_async(f"Zorblax Interleave{i} Study", ABSTRACT) for i in range(10)]
        all_ids = []
        for job in jobs:
            all_ids += self.ingestor.wait_for_job(job)["doc_ids"]
        self.assertEqual(sorted(all_ids), list(range(NUM_BASE_DOCS, NUM_BASE_DOCS + 10)))
        self.assert_counts_in_sync(NUM_BASE_DOCS + 10)

    def test_concurrent_submitters_get_distinct_doc_ids(self):
        jobs, lock = [], threading.Lock()

        def submit(n):
            job = self.ingestor.add_manual_async(f"Zorblax Thread{n} Study", ABSTRACT)
            with lock:
                jobs.append(job)

        threads = [threading.Thread(target=submit, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        ids = [d for j in jobs for d in self.ingestor.wait_for_job(j)["doc_ids"]]
        self.assertEqual(sorted(ids), list(range(NUM_BASE_DOCS, NUM_BASE_DOCS + 8)))

    def test_searches_from_three_threads_during_async_batch(self):
        batch = [self.record(f"Zorblax Bulk{i} Study graph", id=f"bulk-{i}",
                             abstract=ABSTRACT + f" neural token{i}") for i in range(150)]
        path = self.write("batch.json", json.dumps(batch))

        errors, counts, stop = [], [0, 0, 0], threading.Event()

        def searcher(slot):
            queries = ["graph", "neural network", "zorblax", "token7", "learning kernel"]
            try:
                while not stop.is_set():
                    for q in queries:
                        res = self.engine.search(q, page_size=20)
                        for r in res["results"]:
                            self.assertIsInstance(r["title"], str)
                        self.trie.suggest("zor")
                        counts[slot] += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=searcher, args=(i,)) for i in range(3)]
        for t in threads:
            t.start()
        try:
            time.sleep(0.05)
            status = self.ingestor.wait_for_job(self.ingestor.add_json_file_async(path), timeout=120)
            time.sleep(0.05)
        finally:
            stop.set()
            for t in threads:
                t.join()

        self.assertEqual(errors, [])
        self.assertTrue(all(c > 0 for c in counts), f"every thread should have searched: {counts}")
        self.assertEqual((status["status"], len(status["doc_ids"])), ("done", 150))
        self.assert_counts_in_sync(NUM_BASE_DOCS + 150)
        self.assertEqual(self.engine.search("zorblax")["total"], 150)
        self.assert_findable(NUM_BASE_DOCS + 7, ["token7"])


# --------------------------------------------------------------------------- #
class TestPerformance(IngestTestCase):
    def test_one_document_is_indexed_in_under_a_minute(self):
        t0 = time.perf_counter()
        result = self.ingestor.add_manual("Zorblax Speed Study", ABSTRACT)
        searchable = self.engine.search("speed")["total"] == 1
        elapsed = time.perf_counter() - t0
        self.assertTrue(searchable)
        self.assertLess(elapsed, 60.0)
        self.assertLess(result["took_ms"], 60_000)

    def test_async_job_finishes_in_under_a_minute(self):
        t0 = time.perf_counter()
        status = self.ingestor.wait_for_job(self.ingestor.add_manual_async("Zorblax Fast Study", ABSTRACT), timeout=60)
        self.assertEqual(status["status"], "done")
        self.assertLess(time.perf_counter() - t0, 60.0)
        self.assertLess(status["took_ms"], 60_000)


# --------------------------------------------------------------------------- #
class TestMerge(IngestTestCase):
    def add_some_documents(self):
        self.ingestor.add_manual("Zorblax Graph Study", ABSTRACT + " graph neural graph")
        self.ingestor.add_json_file(self.write("m.json", json.dumps(
            [self.record(f"Flurbonic Kernel Item{i}", id=f"m-{i}", abstract=ABSTRACT + " kernel graph") for i in range(6)])))
        self.ingestor.add_text_file(self.write("m.txt", "Zorblax Network Paper\n" + ABSTRACT + " network"))

    def test_merge_delta_keeps_results_identical(self):
        self.add_some_documents()
        self.assertGreater(self.barrels.delta_posting_count(), 0)
        before_tuples, before_searches = self.snapshot()

        stats = self.barrels.merge_delta()
        self.assertGreater(stats["postings_merged"], 0)
        self.assertEqual(self.barrels.delta_posting_count(), 0)

        after_tuples, after_searches = self.snapshot()
        self.assertEqual(after_tuples, before_tuples)
        self.assertEqual(after_searches, before_searches)

    def test_merged_barrels_are_identical_after_a_restart(self):
        self.add_some_documents()
        before_tuples, _ = self.snapshot()
        self.barrels.merge_delta()
        fresh = BarrelIndex(str(self.index_dir))
        try:
            for wid, expected in before_tuples.items():
                self.assertEqual(fresh.get_posting_tuples(wid), expected, msg=f"word_id {wid}")
            self.assertEqual(fresh.delta_posting_count(), 0)
        finally:
            fresh.close()

    def test_adding_after_a_merge_still_works(self):
        self.add_some_documents()
        self.barrels.merge_delta()
        doc_id = self.ingestor.add_manual("Zorblax Afterwards Study", ABSTRACT)["doc_ids"][0]
        self.assert_findable(doc_id, ["afterwards"])

    def test_maybe_merge_waits_for_the_threshold(self):
        ing = DocumentIngestor(self.doc_index, self.lexicon, self.forward, self.barrels, self.trie, merge_every=3)
        ing.add_manual("Zorblax One", ABSTRACT)
        ing.add_manual("Zorblax Two", ABSTRACT)
        self.assertIsNone(ing.maybe_merge())
        self.assertGreater(self.barrels.delta_posting_count(), 0)
        ing.add_manual("Zorblax Three", ABSTRACT)
        stats = ing.maybe_merge()
        self.assertIsNotNone(stats)
        self.assertEqual(self.barrels.delta_posting_count(), 0)
        self.assertIsNone(ing.maybe_merge())          # counter was reset

    def test_force_merges_below_the_threshold(self):
        self.ingestor.add_manual("Zorblax Forced", ABSTRACT)
        self.assertIsNotNone(self.ingestor.maybe_merge(force=True))
        self.assertEqual(self.barrels.delta_posting_count(), 0)

    def test_worker_merges_after_the_threshold(self):
        ing = DocumentIngestor(self.doc_index, self.lexicon, self.forward, self.barrels, self.trie, merge_every=4)
        before = {q: drop_took_ms(self.engine.search(q)) for q in ("graph",)}
        jobs = [ing.add_manual_async(f"Zorblax Worker{i}", ABSTRACT + " graph") for i in range(4)]
        for job in jobs:
            self.assertEqual(ing.wait_for_job(job)["status"], "done")
        ing.close()                                    # drains the queue, so the worker's merge has run
        self.assertEqual(self.barrels.delta_posting_count(), 0)
        self.assertIsNone(ing.last_merge_error)
        after = self.engine.search("graph")
        self.assertEqual(after["total"], before["graph"]["total"] + 4)
        self.assertEqual(self.engine.search("worker0")["total"], 1)


if __name__ == "__main__":
    unittest.main()
