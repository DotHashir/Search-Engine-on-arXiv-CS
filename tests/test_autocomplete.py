"""
Tests for src/autocomplete.py. Uses a small synthetic word list, so no index/ folder is needed.

Run from the project root:
    python -m unittest tests.test_autocomplete -v
"""

import random
import threading
import time
import unittest

from src.autocomplete import AutocompleteTrie, normalize_prefix

# word -> df
WORDS = {
    "graph": 100, "graphs": 60, "gradient": 60, "grain": 5, "grammar": 5,
    "granular": 5, "grab": 1,
    "neural": 90, "network": 80, "neuron": 20,
    "quantum": 40, "quality": 40,
    "schrodinger": 7, "grobner": 3,
}


def brute_force(words, prefix, k=5):
    # Reference ranking: df descending, then alphabetical.
    matches = [w for w in words if w.startswith(prefix)]
    return sorted(matches, key=lambda w: (-words[w], w))[:k]


def make_trie(words=WORDS):
    trie = AutocompleteTrie()
    trie.build(words.items())
    return trie


class TestRanking(unittest.TestCase):
    def test_df_descending_then_alphabetical(self):
        # graph(100) > gradient(60) = graphs(60, alphabetical tie-break) > grain = grammar (5)
        self.assertEqual(make_trie().suggest("gra"),
                         ["graph", "gradient", "graphs", "grain", "grammar"])

    def test_tie_break_is_alphabetical(self):
        self.assertEqual(make_trie().suggest("qu"), ["quality", "quantum"])

    def test_max_five_results(self):
        # "gra" matches 7 words but at most 5 come back.
        self.assertEqual(len(make_trie().suggest("gra")), 5)
        self.assertEqual(len(make_trie().suggest("gra", k=50)), 5)

    def test_k_limits_results(self):
        self.assertEqual(make_trie().suggest("gra", k=2), ["graph", "gradient"])
        self.assertEqual(make_trie().suggest("gra", k=0), [])

    def test_one_letter_prefix(self):
        self.assertEqual(make_trie().suggest("n"), ["neural", "network", "neuron"])

    def test_full_word_is_its_own_completion(self):
        self.assertEqual(make_trie().suggest("neuron"), ["neuron"])

    def test_matches_brute_force_for_every_prefix(self):
        trie = make_trie()
        prefixes = {w[:i] for w in WORDS for i in range(1, len(w) + 1)}
        for p in prefixes:
            self.assertEqual(trie.suggest(p), brute_force(WORDS, p), msg=p)

    def test_matches_brute_force_on_random_words(self):
        rng = random.Random(7)
        words = {"".join(rng.choice("abcde") for _ in range(rng.randint(2, 7))): rng.randint(1, 50)
                 for _ in range(2000)}
        trie = make_trie(words)
        prefixes = {w[:i] for w in words for i in range(1, len(w) + 1)}
        for p in prefixes:
            self.assertEqual(trie.suggest(p), brute_force(words, p), msg=p)

    def test_build_keeps_highest_df_for_duplicates(self):
        trie = AutocompleteTrie()
        trie.build([("alpha", 3), ("alpha", 9), ("alps", 5)])
        self.assertEqual(len(trie), 2)
        self.assertEqual(trie.suggest("al"), ["alpha", "alps"])


class TestEmptyAndUnknown(unittest.TestCase):
    def test_unknown_prefix(self):
        self.assertEqual(make_trie().suggest("zzz"), [])
        self.assertEqual(make_trie().suggest("graphx"), [])

    def test_empty_prefix(self):
        self.assertEqual(make_trie().suggest(""), [])

    def test_trailing_space_means_word_is_finished(self):
        self.assertEqual(make_trie().suggest("graph "), [])
        self.assertEqual(make_trie().suggest("gra\t"), [])

    def test_whitespace_only_and_symbols(self):
        self.assertEqual(make_trie().suggest("   "), [])
        self.assertEqual(make_trie().suggest("!!!"), [])

    def test_empty_trie(self):
        self.assertEqual(AutocompleteTrie().suggest("a"), [])

    def test_only_last_word_is_completed(self):
        self.assertEqual(make_trie().suggest("deep neu"), ["neural", "neuron"])


class TestNormalisation(unittest.TestCase):
    def test_case_is_folded(self):
        trie = make_trie()
        self.assertEqual(trie.suggest("GRA"), trie.suggest("gra"))
        self.assertEqual(trie.suggest("GrA"), trie.suggest("gra"))

    def test_accents_are_folded(self):
        trie = make_trie()
        self.assertEqual(trie.suggest("Schröd"), ["schrodinger"])  # Schröd
        self.assertEqual(trie.suggest("Gröb"), ["grobner"])        # Gröb

    def test_latex_accents_are_folded(self):
        self.assertEqual(make_trie().suggest('Schr\\"od'), ["schrodinger"])

    def test_normalize_prefix(self):
        self.assertEqual(normalize_prefix("GRA"), "gra")
        self.assertEqual(normalize_prefix("graph ne"), "ne")
        self.assertEqual(normalize_prefix("graph "), "")
        self.assertEqual(normalize_prefix(""), "")


class TestInsert(unittest.TestCase):
    def test_new_word_appears_immediately(self):
        trie = make_trie()
        self.assertEqual(trie.suggest("transf"), [])
        self.assertTrue(trie.insert("transformer", 30))
        self.assertEqual(trie.suggest("transf"), ["transformer"])
        self.assertIn("transformer", trie)
        self.assertEqual(len(trie), len(WORDS) + 1)

    def test_new_word_is_ranked_among_existing_ones(self):
        trie = make_trie()
        trie.insert("graphene", 70)
        self.assertEqual(trie.suggest("gra")[:3], ["graph", "graphene", "gradient"])

    def test_low_df_new_word_does_not_displace_full_list(self):
        trie = make_trie()
        before = trie.suggest("gra")
        trie.insert("graze", 1)  # 6th best of 8 words: must not show up
        self.assertEqual(trie.suggest("gra"), before)

    def test_df_increase_reorders_results(self):
        trie = make_trie()
        self.assertEqual(trie.suggest("gra")[0], "graph")
        trie.insert("grain", 500)
        self.assertEqual(trie.suggest("gra")[0], "grain")
        self.assertEqual(trie.suggest("gra").count("grain"), 1)  # no duplicates

    def test_df_increase_can_promote_word_outside_the_top_list(self):
        trie = make_trie()
        self.assertNotIn("grab", trie.suggest("gra"))
        trie.insert("grab", 1000)
        self.assertEqual(trie.suggest("gra")[0], "grab")

    def test_lower_or_equal_df_is_ignored(self):
        trie = make_trie()
        self.assertFalse(trie.insert("graph", 10))
        self.assertFalse(trie.insert("graph", 100))
        self.assertEqual(trie.suggest("gra")[0], "graph")

    def test_insert_normalises_and_rejects_blank(self):
        trie = make_trie()
        self.assertFalse(trie.insert("   ", 5))
        self.assertTrue(trie.insert("  Zebra ", 5))
        self.assertEqual(trie.suggest("zeb"), ["zebra"])

    def test_insert_many(self):
        trie = make_trie()
        changed = trie.insert_many([("zebra", 3), ("zeal", 4), ("graph", 1)])
        self.assertEqual(changed, 2)  # graph's lower df is ignored
        self.assertEqual(trie.suggest("ze"), ["zeal", "zebra"])

    def test_incremental_inserts_match_brute_force(self):
        rng = random.Random(11)
        words = dict(WORDS)
        trie = make_trie()
        for _ in range(1500):
            w = "".join(rng.choice("abcde") for _ in range(rng.randint(2, 6)))
            df = rng.randint(1, 120)
            trie.insert(w, df)
            words[w] = max(words.get(w, 0), df)
        prefixes = {w[:i] for w in words for i in range(1, len(w) + 1)}
        for p in prefixes:
            self.assertEqual(trie.suggest(p), brute_force(words, p), msg=p)


class TestConcurrency(unittest.TestCase):
    def test_concurrent_reads_while_writer_inserts(self):
        trie = make_trie()
        errors = []
        start = threading.Barrier(4)

        def writer():
            start.wait()
            for i in range(2000):
                trie.insert(f"zz{i}", i + 1)

        def reader():
            start.wait()
            for _ in range(5000):
                result = trie.suggest("zz")
                ranked = sorted(result, key=lambda w: (-trie._df[w], w))
                if result != ranked or len(result) > 5 or len(set(result)) != len(result):
                    errors.append(result)
                if trie.suggest("gra")[0] != "graph":
                    errors.append("graph lost")

        threads = [threading.Thread(target=writer)] + [threading.Thread(target=reader) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(trie.suggest("zz")[0], "zz1999")
        self.assertEqual(len(trie), len(WORDS) + 2000)

    def test_concurrent_writers(self):
        trie = AutocompleteTrie()

        def writer(offset):
            for i in range(500):
                trie.insert(f"w{offset}x{i}", offset * 1000 + i)

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(trie), 2000)
        self.assertEqual(trie.suggest("w")[0], "w3x499")


class TestTiming(unittest.TestCase):
    def test_each_suggest_call_is_under_100_ms(self):
        # 50,000 synthetic words, so 1-letter prefixes cover thousands of completions.
        rng = random.Random(3)
        words = {}
        while len(words) < 50000:
            words["".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(rng.randint(3, 10)))] = rng.randint(1, 5000)
        trie = make_trie(words)

        prefixes = [chr(c) for c in range(97, 123)]  # worst case: every 1-letter prefix
        prefixes += [w[:rng.randint(1, 5)] for w in rng.sample(sorted(words), 1000)]

        worst = 0.0
        for p in prefixes:
            t0 = time.perf_counter()
            trie.suggest(p)
            worst = max(worst, (time.perf_counter() - t0) * 1000)
        self.assertLess(worst, 100.0, f"slowest suggest() took {worst:.3f} ms")


if __name__ == "__main__":
    unittest.main()
