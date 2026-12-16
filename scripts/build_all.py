#!/usr/bin/env python3
"""
Builds the whole search index with one command, using the same builder calls as the README and
each module's __main__:

    doc_index -> lexicon -> forward_index -> inverted_index -> barrels -> (optional) embeddings

Usage (from the project root):
    python scripts/build_all.py                  # 1,000-paper sample -> index/
    python scripts/build_all.py --full           # 75,000-paper dataset (decompresses the .gz if needed)
    python scripts/build_all.py --index-dir /tmp/idx --clean --yes
    python scripts/build_all.py --glove path/to/glove.txt

For every step it prints the time taken and the peak RAM of the build process so far, then a summary
table, the total time, and a check against the RAM limit in docs/requirements.md
(2 GB below 100,000 documents, 4 GB from 100,000 documents).

Semantic embeddings are optional: they are built only if src/semantic.py (providing build_embeddings)
and a GloVe .txt file (auto-detected in data/glove/ or passed via --glove) both exist; otherwise the step is skipped.

Exit code: 0 = everything built (and within the RAM limit), 1 = a step failed or RAM limit exceeded,
2 = bad usage (missing dataset / GloVe file, clean refused).
"""

import argparse
import gc
import gzip
import importlib
import os
import shutil
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Callable, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.barrels import BarrelIndex
from src.doc_index import DocumentIndex
from src.forward_index import ForwardIndex
from src.inverted_index import InvertedIndex
from src.lexicon import Lexicon

DATA_DIR = PROJECT_ROOT / "data"
SAMPLE_CANDIDATES = (DATA_DIR / "arxiv_cs_sample.jsonl", DATA_DIR / "sample_1000.jsonl")
FULL_JSONL = DATA_DIR / "arxiv_cs_subset.jsonl"
FULL_GZ = DATA_DIR / "arxiv_cs_subset.jsonl.gz"
GLOVE_DIR = DATA_DIR / "glove"
PREBUILT_EMBEDDINGS_DIR = DATA_DIR / "embeddings"
PREFERRED_GLOVE_FILES = (
    "wiki_giga_2024_100_MFT20_vectors_seed_2024_alpha_0.75_eta_0.05.050_combined.txt",
    "glove.6B.100d.txt",
)
SEMANTIC_MODULE = PROJECT_ROOT / "src" / "semantic.py"


def find_default_glove() -> Optional[Path]:
    """Return a GloVe .txt file in data/glove/, preferring known 100d filenames."""
    if not GLOVE_DIR.is_dir():
        return None
    for name in PREFERRED_GLOVE_FILES:
        candidate = GLOVE_DIR / name
        if candidate.is_file():
            return candidate
    txt_files = sorted(p for p in GLOVE_DIR.glob("*.txt") if p.is_file())
    return txt_files[0] if txt_files else None

PROTECTED_PROJECT_DIRS = {"src", "data", "docs", "api", "frontend", "tests", "scripts", ".git", "node_modules"}

NUM_BARRELS = 32
MB = 1024 * 1024
RAM_LIMIT_SMALL_MB = 2 * 1024      # < 100,000 documents
RAM_LIMIT_LARGE_MB = 4 * 1024      # >= 100,000 documents


# --------------------------------------------------------------------------- #
# Peak memory of this process
# --------------------------------------------------------------------------- #
class PeakMemory:
    """
    Peak resident memory of the build process. Uses psutil when it is installed, then the operating
    system's own high-water mark (Windows PeakWorkingSetSize / Unix ru_maxrss), and falls back to
    tracemalloc (Python allocations only, and slower) when none of those is available.
    """

    def __init__(self, force_tracemalloc: bool = False):
        self.source = "tracemalloc"
        self._readers: List[Callable[[], Optional[int]]] = []
        if not force_tracemalloc:
            for name, factory in (("psutil", self._psutil_reader), ("OS peak RSS", self._native_reader)):
                reader = factory()
                if reader is not None and reader() is not None:
                    self._readers.append(reader)
                    self.source = name if self.source == "tracemalloc" else self.source + " + " + name
        if not self._readers:
            tracemalloc.start()

    @staticmethod
    def _psutil_reader() -> Optional[Callable[[], Optional[int]]]:
        try:
            import psutil
        except ImportError:
            return None
        process = psutil.Process()

        def read() -> Optional[int]:
            info = process.memory_info()
            return getattr(info, "peak_wset", None) or info.rss   # peak_wset exists on Windows only
        return read

    @staticmethod
    def _native_reader() -> Optional[Callable[[], Optional[int]]]:
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes

                class COUNTERS(ctypes.Structure):
                    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                psapi = ctypes.WinDLL("psapi", use_last_error=True)
                kernel32.GetCurrentProcess.restype = wintypes.HANDLE
                psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(COUNTERS), wintypes.DWORD]
                handle = kernel32.GetCurrentProcess()

                def read() -> Optional[int]:
                    counters = COUNTERS()
                    counters.cb = ctypes.sizeof(COUNTERS)
                    if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                        return None
                    return int(counters.PeakWorkingSetSize)
                return read
            except (OSError, AttributeError, ImportError):
                return None
        try:
            import resource
        except ImportError:
            return None
        scale = 1 if sys.platform == "darwin" else 1024      # ru_maxrss: bytes on macOS, KiB on Linux

        def read() -> Optional[int]:
            return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * scale
        return read

    def peak_bytes(self) -> int:
        values = [v for v in (reader() for reader in self._readers) if v is not None]
        if values:
            return max(values)
        return tracemalloc.get_traced_memory()[1]

    def peak_mb(self) -> float:
        return self.peak_bytes() / MB


# --------------------------------------------------------------------------- #
# Steps
# --------------------------------------------------------------------------- #
class StepResult:
    def __init__(self, name: str):
        self.name = name
        self.status = "ok"          # ok | skipped | FAILED
        self.seconds = 0.0
        self.peak_mb = 0.0
        self.detail = ""


def file_mb(path: Path) -> float:
    return path.stat().st_size / MB if path.exists() else 0.0


def decompress_full_dataset() -> str:
    # data/arxiv_cs_subset.jsonl.gz -> data/arxiv_cs_subset.jsonl (written to a .tmp file first).
    tmp = FULL_JSONL.with_suffix(".jsonl.tmp")
    try:
        with gzip.open(FULL_GZ, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, length=4 * MB)
        os.replace(tmp, FULL_JSONL)
    finally:
        tmp.unlink(missing_ok=True)
    return f"{file_mb(FULL_JSONL):.0f} MB"


def build_doc_index(index_dir: Path, dataset: Path) -> str:
    doc_idx = DocumentIndex(index_dir=str(index_dir))
    try:
        count = doc_idx.build_from_jsonl(str(dataset))
    finally:
        doc_idx.close()
    return f"{count:,} documents"


def build_lexicon(index_dir: Path) -> str:
    lex = Lexicon(index_dir=str(index_dir))
    vocab = lex.build_from_doc_info(str(index_dir / "doc_info.jsonl"), include_authors=True)
    return f"{vocab:,} words, {file_mb(lex.lexicon_path):.1f} MB"


def build_forward_index(index_dir: Path) -> str:
    lex = Lexicon(index_dir=str(index_dir))
    lex.load()
    fwd = ForwardIndex(index_dir=str(index_dir))
    count = fwd.build_from_doc_info(str(index_dir / "doc_info.jsonl"), lex)
    return f"{count:,} documents, {file_mb(fwd.bin_path):.1f} MB"


def build_inverted_index(index_dir: Path) -> str:
    lex = Lexicon(index_dir=str(index_dir))
    vocab = lex.load()
    fwd = ForwardIndex(index_dir=str(index_dir))
    inv = InvertedIndex(index_dir=str(index_dir))
    try:
        words, postings = inv.build_from_forward_index(fwd, vocab_size=vocab, num_passes=1)
    finally:
        inv.close()
    return f"{words:,} words, {postings:,} postings, {file_mb(inv.bin_path):.1f} MB"


def build_barrels(index_dir: Path) -> str:
    inv = InvertedIndex(index_dir=str(index_dir))
    barrels = BarrelIndex(index_dir=str(index_dir))
    try:
        stats = barrels.build_from_inverted_index(inv, num_barrels=NUM_BARRELS, build_short=True)
        # Sanity check: barrels must return exactly what the monolithic inverted index returns.
        step = max(1, stats["vocab_size"] // 2000)
        checked = range(0, min(inv.num_words, stats["vocab_size"]), step)
        mismatches = sum(1 for wid in checked if barrels.get_posting_tuples(wid) != inv.get_posting_tuples(wid))
        if mismatches:
            raise RuntimeError(f"{mismatches} of {len(checked)} sampled words differ between barrels and inverted index")
        return (f"{stats['num_barrels']} barrels, {stats['total_postings']:,} postings, "
                f"verified {len(checked):,} words")
    finally:
        inv.close()
        barrels.close()


def has_prebuilt_embeddings() -> bool:
    return (PREBUILT_EMBEDDINGS_DIR / "embeddings.npy").is_file() and (
        PREBUILT_EMBEDDINGS_DIR / "embedding_vocab.json"
    ).is_file()


def build_embeddings_step(index_dir: Path, glove_path: Optional[Path]) -> str:
    # src/semantic.py: build_embeddings(glove_path, lexicon, index_dir) or
    # build_embeddings_from_prebuilt(prebuilt_dir, lexicon, index_dir). Both need a LOADED lexicon.
    module = importlib.import_module("src.semantic")
    lex = Lexicon(index_dir=str(index_dir))
    lex.load()

    if glove_path is not None and glove_path.is_file():
        build_embeddings = getattr(module, "build_embeddings", None)
        if build_embeddings is None:
            raise RuntimeError("src/semantic.py has no build_embeddings function")
        words_kept, seconds = build_embeddings(str(glove_path), lex, str(index_dir))
        source = glove_path.name
    else:
        build_from_prebuilt = getattr(module, "build_embeddings_from_prebuilt", None)
        if build_from_prebuilt is None:
            raise RuntimeError("src/semantic.py has no build_embeddings_from_prebuilt function")
        words_kept, seconds = build_from_prebuilt(str(PREBUILT_EMBEDDINGS_DIR), lex, str(index_dir))
        source = "data/embeddings"

    emb = index_dir / "embeddings.npy"
    size = f", {file_mb(emb):.1f} MB" if emb.exists() else ""
    return f"{words_kept:,} words kept of {len(lex):,} in {seconds:.2f}s{size} ({source})"


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
def format_seconds(seconds: float) -> str:
    if seconds >= 60:
        return f"{int(seconds // 60)}m {seconds % 60:04.1f}s"
    return f"{seconds:.2f}s"


def run_step(results: List[StepResult], memory: PeakMemory, name: str, fn: Callable[[], str]) -> bool:
    result = StepResult(name)
    results.append(result)
    print(f"\n[{len(results)}] {name} ...", flush=True)
    t0 = time.perf_counter()
    try:
        result.detail = fn() or ""
    except Exception as exc:  # noqa: BLE001 - report any failure in the summary
        result.status = "FAILED"
        result.detail = f"{type(exc).__name__}: {exc}"
    result.seconds = time.perf_counter() - t0
    gc.collect()
    result.peak_mb = memory.peak_mb()
    print(f"    {result.status.upper() if result.status != 'ok' else 'done'} in {format_seconds(result.seconds)}"
          f" | peak RAM so far {result.peak_mb:,.0f} MB | {result.detail}", flush=True)
    return result.status == "ok"


def skip_step(results: List[StepResult], memory: PeakMemory, name: str, reason: str) -> None:
    result = StepResult(name)
    result.status, result.detail, result.peak_mb = "skipped", reason, memory.peak_mb()
    results.append(result)
    print(f"\n[{len(results)}] {name}: skipped - {reason}", flush=True)


def print_summary(results: List[StepResult], total_seconds: float, memory: PeakMemory,
                  num_docs: Optional[int], index_dir: Path) -> bool:
    print("\n" + "=" * 100)
    print(f"{'Step':<28}{'Status':<9}{'Time':>10}{'Peak RAM':>12}   Detail")
    print("-" * 100)
    for r in results:
        time_col = format_seconds(r.seconds) if r.status != "skipped" else "-"
        print(f"{r.name:<28}{r.status:<9}{time_col:>10}{r.peak_mb:>9,.0f} MB   {r.detail}")
    print("-" * 100)
    peak = memory.peak_mb()
    limit = RAM_LIMIT_LARGE_MB if (num_docs or 0) >= 100_000 else RAM_LIMIT_SMALL_MB
    within = peak <= limit
    print(f"Total time: {format_seconds(total_seconds)}   |   index: {index_dir}")
    print(f"Peak RAM of the build ({memory.source}): {peak:,.0f} MB; "
          f"limit {limit // 1024} GB for {'>= 100,000' if limit == RAM_LIMIT_LARGE_MB else '< 100,000'} documents "
          f"-> {'PASS' if within else 'FAIL'}")
    print("=" * 100)
    return within


def safe_to_delete(path: Path) -> Optional[str]:
    # Returns a reason when deleting this folder would be dangerous, else None.
    path = path.resolve()
    if path == path.parent:
        return "it is a filesystem root"
    if path == PROJECT_ROOT or path in PROJECT_ROOT.parents:
        return "it contains the project itself"
    if path == Path.home().resolve() or path in Path.home().resolve().parents:
        return "it is your home folder (or above it)"
    if PROJECT_ROOT in path.parents:               # inside the project: only index-like folders may go
        top = path.relative_to(PROJECT_ROOT).parts[0]
        if top in PROTECTED_PROJECT_DIRS:
            return f"it is part of the project's '{top}' folder"
    for marker in ("src", ".git", "data", "api"):
        if (path / marker).exists():
            return f"it contains a '{marker}' folder, so it does not look like an index folder"
    return None


def clean_index_dir(index_dir: Path, assume_yes: bool) -> bool:
    if not index_dir.exists():
        return True
    reason = safe_to_delete(index_dir)
    if reason:
        print(f"Refusing to delete {index_dir}: {reason}.")
        return False
    if not assume_yes:
        n_files = sum(1 for p in index_dir.rglob("*") if p.is_file())
        try:
            answer = input(f"Delete {index_dir} ({n_files} files) before building? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Not confirmed; nothing deleted.")
            return False
    shutil.rmtree(index_dir)
    print(f"Deleted {index_dir}")
    return True


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build the complete search index (see the module docstring).")
    parser.add_argument("--full", action="store_true",
                        help="use the 75,000-paper data/arxiv_cs_subset.jsonl (decompressed from the .gz if missing)")
    parser.add_argument("--index-dir", default=str(PROJECT_ROOT / "index"), help="output folder (default: <project>/index)")
    parser.add_argument("--glove", default=None, help="GloVe .txt file (default: auto-detect in data/glove/)")
    parser.add_argument("--clean", action="store_true", help="delete the index folder first (asks unless --yes)")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation with --clean")
    args = parser.parse_args(argv)
    index_dir = Path(args.index_dir).resolve()

    # ---- validate inputs BEFORE touching (or deleting) anything ---- #
    need_decompress = False
    if args.full:
        dataset = FULL_JSONL
        if not FULL_JSONL.exists():
            if not FULL_GZ.exists():
                print(f"Dataset not found: neither {FULL_JSONL} nor {FULL_GZ} exists.")
                return 2
            need_decompress = True
    else:
        dataset = next((p for p in SAMPLE_CANDIDATES if p.exists()), None)
        if dataset is None:
            print("Sample dataset not found; looked for: " + ", ".join(str(p) for p in SAMPLE_CANDIDATES))
            return 2

    glove_given = args.glove is not None
    glove_path = Path(args.glove) if glove_given else find_default_glove()
    if glove_given and not glove_path.is_file():
        print(f"GloVe file not found: {glove_path}")
        return 2

    if args.clean and not clean_index_dir(index_dir, args.yes):
        return 2

    memory = PeakMemory()
    print(f"Building index in {index_dir}")
    print(f"Dataset: {dataset} ({'75,000-paper full set' if args.full else 'sample'})   |   memory source: {memory.source}")

    results: List[StepResult] = []
    t_start = time.perf_counter()
    index_dir.mkdir(parents=True, exist_ok=True)

    ok = True
    if need_decompress:
        ok = run_step(results, memory, "decompress dataset", decompress_full_dataset)
    steps = [
        ("doc_index", lambda: build_doc_index(index_dir, dataset)),
        ("lexicon", lambda: build_lexicon(index_dir)),
        ("forward_index", lambda: build_forward_index(index_dir)),
        ("inverted_index", lambda: build_inverted_index(index_dir)),
        (f"barrels ({NUM_BARRELS})", lambda: build_barrels(index_dir)),
    ]
    for name, fn in steps:
        if not ok:
            skip_step(results, memory, name, "an earlier step failed")
            continue
        ok = run_step(results, memory, name, fn)

    # ---- optional: semantic embeddings ---- #
    if not ok:
        skip_step(results, memory, "semantic embeddings", "an earlier step failed")
    elif not SEMANTIC_MODULE.exists():
        skip_step(results, memory, "semantic embeddings", "src/semantic.py does not exist yet")
    elif glove_path is not None and glove_path.is_file():
        ok = run_step(results, memory, "semantic embeddings", lambda: build_embeddings_step(index_dir, glove_path))
    elif not glove_given and has_prebuilt_embeddings():
        ok = run_step(results, memory, "semantic embeddings", lambda: build_embeddings_step(index_dir, None))
    else:
        skip_step(results, memory, "semantic embeddings", f"No GloVe .txt file in {GLOVE_DIR} and no {PREBUILT_EMBEDDINGS_DIR}")
    if results[-1].status == "skipped" and (index_dir / "embeddings.npy").exists():
        print(f"\nWARNING: {index_dir / 'embeddings.npy'} is left over from an earlier build and does not match "
              "the lexicon just built. Delete it or rebuild with --clean.")

    num_docs = None
    try:
        num_docs = DocumentIndex(index_dir=str(index_dir)).num_docs
    except Exception:  # noqa: BLE001
        pass
    within_limit = print_summary(results, time.perf_counter() - t_start, memory, num_docs, index_dir)
    return 0 if ok and within_limit else 1


if __name__ == "__main__":
    sys.exit(main())
