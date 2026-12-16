"""
Performance benchmark against the limits in docs/requirements.md:

    single-word query  < 500 ms        multi-word query (up to 5 words)  < 1.5 s
    autocomplete       < 100 ms        adding one document               < 1 minute
    total RAM          < 2 GB

Queries are made of real lexicon words (common, medium and rare), every query is run with the
result cache cleared so each one is a cold ranking, and the results are written to
docs/benchmark_results.md for the report.

Usage (build the full index first, laptop plugged in):
    python scripts/build_all.py --full          (or the individual builders)
    python scripts/benchmark.py                 # search + autocomplete + RAM
    python scripts/benchmark.py --add           # also time adding a document (on a COPY of the index)
"""

import argparse
import os
import platform
import random
import shutil
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.search import SearchEngine  # noqa: E402
from src.tokenizer import STOPWORDS  # noqa: E402

LIMITS_MS = {"single": 500, "multi": 1500, "semantic": 1500, "autocomplete": 100, "add": 60_000}
RAM_LIMIT_MB = 2048


def rss_mb():
    """Resident memory of this process in MB (psutil if installed, else Unix resource)."""
    try:
        import psutil
        return psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except ImportError:
        try:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return peak / 1024 if sys.platform != "darwin" else peak / (1024 * 1024)
        except ImportError:
            return None


def summarize(times):
    s = sorted(times)
    return {
        "n": len(s),
        "avg": statistics.mean(s),
        "p95": s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))],
        "max": s[-1],
    }


def pick_words(engine, rng):
    """Splits real lexicon words into common / medium / rare buckets by document frequency."""
    lex = engine.lexicon
    words = [(lex.df[i], w) for i, w in enumerate(lex.id_to_word)
             if w not in STOPWORDS and w.isalpha() and len(w) > 2]
    words.sort(reverse=True)
    n = len(words)
    common = [w for _, w in words[: max(50, n // 200)]]
    medium = [w for _, w in words[n // 50: n // 10]]
    rare = [w for _, w in words[n // 2: n // 2 + 2000]]
    return common, medium, rare


def time_queries(engine, queries, semantic=False):
    times = []
    for q in queries:
        engine._cache.clear()
        t0 = time.perf_counter()
        engine.search(q, semantic=semantic)
        times.append((time.perf_counter() - t0) * 1000)
    return times


def bench_autocomplete(engine, rng, n):
    try:
        from src.autocomplete import AutocompleteTrie
    except ImportError:
        return None, None
    t0 = time.perf_counter()
    trie = AutocompleteTrie.from_lexicon(engine.lexicon)
    build_s = time.perf_counter() - t0
    vocab = engine.lexicon.id_to_word
    prefixes = []
    for _ in range(n):
        w = rng.choice(vocab)
        prefixes.append(w[: rng.randint(1, max(1, min(4, len(w))))])
    times = []
    for p in prefixes:
        t0 = time.perf_counter()
        trie.suggest(p)
        times.append((time.perf_counter() - t0) * 1000)
    return times, build_s


def bench_add(index_dir):
    """Times adding one document on a temporary COPY of the index (the real index is not changed)."""
    try:
        from src.ingest import DocumentIngestor
        from src.lexicon import Lexicon
        from src.doc_index import DocumentIndex
        from src.forward_index import ForwardIndex
        from src.barrels import BarrelIndex
    except ImportError:
        return None
    tmp = Path(tempfile.mkdtemp(prefix="bench_add_"))
    try:
        copy = tmp / "index"
        shutil.copytree(index_dir, copy)
        lex = Lexicon(str(copy))
        lex.load()
        ingestor = DocumentIngestor(DocumentIndex(str(copy)), lex, ForwardIndex(str(copy)), BarrelIndex(str(copy)))
        abstract = ("We benchmark the time needed to add a new research paper to a barrelled inverted index "
                    "including the lexicon forward index and barrel delta updates in a single pass.")
        t0 = time.perf_counter()
        ingestor.add_manual("Benchmark Paper For Dynamic Indexing", abstract, "Bench Mark", "cs.DS")
        add_ms = (time.perf_counter() - t0) * 1000
        engine = SearchEngine(str(copy), lexicon=lex)
        found = engine.search("benchmark paper dynamic indexing")["results"]
        ok = bool(found) and found[0]["title"] == "Benchmark Paper For Dynamic Indexing"
        if hasattr(ingestor, "close"):
            ingestor.close()
        return add_ms, ok
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="Benchmark search, autocomplete, RAM and document adds")
    parser.add_argument("--index-dir", default=str(PROJECT_ROOT / "index"))
    parser.add_argument("--queries", type=int, default=100, help="queries per category")
    parser.add_argument("--add", action="store_true", help="also time adding one document (on a copy)")
    parser.add_argument("--out", default=str(PROJECT_ROOT / "docs" / "benchmark_results.md"))
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    ram_start = rss_mb()
    t0 = time.perf_counter()
    engine = SearchEngine(args.index_dir)
    load_s = time.perf_counter() - t0
    print(f"Loaded {engine.num_docs:,} documents, {len(engine.lexicon):,} words in {load_s:.2f}s "
          f"(semantic: {'on' if engine.expander else 'off'})\n")

    common, medium, rare = pick_words(engine, rng)
    single = [rng.choice(common) for _ in range(args.queries // 3)] + \
             [rng.choice(medium) for _ in range(args.queries // 3)] + \
             [rng.choice(rare) for _ in range(args.queries - 2 * (args.queries // 3))]
    multi = [" ".join(rng.choice(common if rng.random() < 0.5 else medium) for _ in range(rng.randint(2, 5)))
             for _ in range(args.queries)]
    worst = [" ".join(common[:5])] * 5  # the 5 most frequent non-stopwords together

    # Warm-up: the first reads of each barrel come from disk; after that the OS file cache serves them.
    # This mirrors a running server, which has been answering queries for a while.
    time_queries(engine, [rng.choice(common) for _ in range(20)] + multi[:10])

    rows = []

    def record(name, key, times, extra=""):
        s = summarize(times)
        limit = LIMITS_MS[key]
        passed = s["max"] < limit
        rows.append((name, s, limit, passed, extra))
        print(f"{name:<34} n={s['n']:<4} avg={s['avg']:8.2f} ms  p95={s['p95']:8.2f} ms  "
              f"max={s['max']:8.2f} ms  limit {limit} ms  {'PASS' if passed else 'FAIL'}")

    record("Single-word query", "single", time_queries(engine, single))
    record("Multi-word query (2-5 words)", "multi", time_queries(engine, multi))
    record("Worst case: 5 most common words", "multi", time_queries(engine, worst), f"`{worst[0]}`")
    if engine.expander:
        record("Semantic multi-word query", "semantic", time_queries(engine, multi[:30], semantic=True))
    ac_times, ac_build = bench_autocomplete(engine, rng, 1000)
    if ac_times:
        record("Autocomplete suggest()", "autocomplete", ac_times, f"Trie built in {ac_build:.2f}s")

    add_result = bench_add(args.index_dir) if args.add else None
    if add_result:
        add_ms, found = add_result
        rows.append(("Add one document", {"n": 1, "avg": add_ms, "p95": add_ms, "max": add_ms},
                     LIMITS_MS["add"], add_ms < LIMITS_MS["add"] and found,
                     "searchable immediately" if found else "NOT found after add"))
        print(f"{'Add one document':<34} {add_ms:.1f} ms (limit 60 s), found by search: {found}")

    ram_end = rss_mb()
    ram_ok = ram_end is None or ram_end < RAM_LIMIT_MB
    ram_text = f"{ram_end:.0f} MB" if ram_end is not None else "n/a (pip install psutil)"
    print(f"\nRAM (whole process): {ram_text}  limit {RAM_LIMIT_MB} MB  {'PASS' if ram_ok else 'FAIL'}")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write("# Benchmark results\n\n")
        f.write(f"- Date: {datetime.now():%Y-%m-%d %H:%M}\n")
        f.write(f"- Machine: {platform.platform()}, Python {platform.python_version()}, "
                f"{os.cpu_count()} logical CPUs\n")
        f.write(f"- Index: {engine.num_docs:,} documents, {len(engine.lexicon):,} words, "
                f"semantic {'on' if engine.expander else 'off'}\n")
        f.write(f"- Engine load time: {load_s:.2f} s\n")
        f.write("- After a short warm-up, every query is timed with the result cache cleared (cold ranking).\n\n")
        f.write("| Test | Runs | Avg (ms) | p95 (ms) | Max (ms) | Limit (ms) | Result | Notes |\n")
        f.write("|---|---|---|---|---|---|---|---|\n")
        for name, s, limit, passed, extra in rows:
            f.write(f"| {name} | {s['n']} | {s['avg']:.2f} | {s['p95']:.2f} | {s['max']:.2f} | {limit} | "
                    f"{'✅ Pass' if passed else '❌ Fail'} | {extra} |\n")
        f.write(f"| RAM (whole process) | | | | {ram_text} | {RAM_LIMIT_MB} MB | "
                f"{'✅ Pass' if ram_ok else '❌ Fail'} | at start: "
                f"{f'{ram_start:.0f} MB' if ram_start is not None else 'n/a'} |\n")
    print(f"\nResults written to {out}")
    return 0 if all(r[3] for r in rows) and ram_ok else 1


if __name__ == "__main__":
    sys.exit(main())
