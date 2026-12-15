"""
Dynamic document addition: JSON file, plain-text file or manual entry, indexed without blocking search.

Pipeline (one batch, run while holding the ingest lock so two uploads can never interleave doc_ids):
    DocumentIndex.add_document          -> assigns the next doc_id (None = duplicate, skipped)
    tokenize_document                   -> tokens (title / abstract / authors)
    Lexicon.update_from_documents       -> new words + df/cf, saved ONCE per batch
    ForwardIndex.add_documents          -> forward index entries, returns the terms for the postings
    BarrelIndex.add_documents           -> postings go to the barrels' delta log (searchable at once)
    AutocompleteTrie.insert             -> new / updated words with their new df

The InvertedIndex is not touched: search reads from the barrels only.

Non-blocking use: every entry point has an *_async twin that returns a job_id immediately. One
background worker thread processes the jobs in order and, once at least `merge_every` (200)
documents have been added since the last merge, folds the delta log into the barrels with
BarrelIndex.merge_delta() (which does not block readers).
"""

import argparse
import json
import os
import queue
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

try:
    from src.autocomplete import AutocompleteTrie
    from src.barrels import BarrelIndex
    from src.doc_index import DocumentIndex
    from src.forward_index import ForwardIndex
    from src.lexicon import Lexicon
    from src.tokenizer import Token, tokenize, tokenize_document
except ImportError:
    from autocomplete import AutocompleteTrie
    from barrels import BarrelIndex
    from doc_index import DocumentIndex
    from forward_index import ForwardIndex
    from lexicon import Lexicon
    from tokenizer import Token, tokenize, tokenize_document

MIN_ABSTRACT_WORDS = 10
DEFAULT_CATEGORIES = "cs.IR"
MERGE_EVERY = 200          # merge the delta log into the barrels after this many added documents
MAX_JOBS_KEPT = 1000       # finished jobs remembered for get_job_status()

JOB_QUEUED, JOB_RUNNING, JOB_DONE, JOB_FAILED = "queued", "running", "done", "failed"

PathLike = Union[str, Path]


# --------------------------------------------------------------------------- #
# Input parsing and validation (pure functions, no index access)
# --------------------------------------------------------------------------- #
def _read_text(path: Path) -> str:
    # UTF-8 (BOM tolerated) first, latin-1 as a fallback that can decode any byte string.
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _parse_jsonl(text: str, name: str) -> List[Any]:
    records = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{name}: line {line_no} is not valid JSON ({exc.msg})") from None
    return records


def read_json_records(path: PathLike) -> List[Dict[str, Any]]:
    # Reads a .json array, a single .json object, or a .jsonl/.ndjson file into a list of dicts.
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".json", ".jsonl", ".ndjson"):
        raise ValueError(f"{path.name}: expected a .json or .jsonl file, got {suffix or 'no extension'!r}")
    text = _read_text(path)

    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            try:  # some .json files are really JSON Lines
                data = _parse_jsonl(text, path.name)
            except ValueError:
                raise ValueError(f"{path.name}: not valid JSON ({exc.msg} at line {exc.lineno})") from None
    else:
        data = _parse_jsonl(text, path.name)

    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError(f"{path.name}: expected a JSON array or object of paper records")
    if not data:
        raise ValueError(f"{path.name}: contains no records")
    for i, rec in enumerate(data, start=1):
        if not isinstance(rec, dict):
            raise ValueError(f"{path.name}: record {i} is not a JSON object")
    return data


def read_text_record(path: PathLike) -> Dict[str, str]:
    # First non-empty line = title, everything after it = abstract.
    path = Path(path)
    lines = _read_text(path).splitlines()
    title_idx = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if title_idx is None:
        raise ValueError(f"{path.name}: the file is empty")
    return {"title": lines[title_idx], "abstract": " ".join(lines[title_idx + 1:])}


def _as_text(value: Any) -> str:
    # Dataset fields may be strings or lists (e.g. authors_parsed style); flatten to one string.
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v).strip() for v in value if str(v).strip())
    return str(value).strip()


# --------------------------------------------------------------------------- #
# DocumentIngestor
# --------------------------------------------------------------------------- #
class DocumentIngestor:
    """
    Adds new papers to the live index. Takes the SHARED index objects (the same instances the
    search engine uses), so a document is searchable the moment add_*() returns.
    """

    def __init__(self, doc_index: DocumentIndex, lexicon: Lexicon, forward_index: ForwardIndex,
                 barrels: BarrelIndex, trie: Optional[AutocompleteTrie] = None,
                 merge_every: int = MERGE_EVERY):
        self.doc_index = doc_index
        self.lexicon = lexicon
        self.forward_index = forward_index
        self.barrels = barrels
        self.trie = trie
        self.merge_every = max(1, merge_every)

        self._ingest_lock = threading.RLock()   # one batch through the pipeline at a time
        self._added_since_merge = 0             # guarded by _ingest_lock
        self._id_lock = threading.Lock()
        self._local_counter = 0
        self.last_merge_error: Optional[str] = None

        self._queue: "queue.Queue[Optional[Tuple[str, Callable[[], Dict[str, Any]]]]]" = queue.Queue()
        self._jobs: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._jobs_lock = threading.Lock()
        self._job_counter = 0
        self._worker: Optional[threading.Thread] = None

    # ----------------------------- validation ------------------------------ #
    def _generate_id(self) -> str:
        with self._id_lock:
            self._local_counter += 1
            return f"local-{int(time.time() * 1000)}-{self._local_counter}"

    def _prepare_record(self, raw: Dict[str, Any], label: str) -> Dict[str, Any]:
        """
        Validates one paper and fills in what the index needs: an id, versions and update_date
        (today's date, so recency ranking works). Raises ValueError with a clear message.
        """
        title = " ".join(_as_text(raw.get("title")).split())
        abstract = " ".join(_as_text(raw.get("abstract")).split())
        if not title:
            raise ValueError(f"{label}: title is required")
        if not abstract:
            raise ValueError(f"{label}: abstract is required")
        n_words = len(abstract.split())
        if n_words < MIN_ABSTRACT_WORDS:
            raise ValueError(f"{label}: abstract must have at least {MIN_ABSTRACT_WORDS} words (got {n_words})")

        now = datetime.now(timezone.utc)
        versions = raw.get("versions")
        if not isinstance(versions, list) or not versions:
            versions = [{"version": "v1", "created": formatdate(now.timestamp(), usegmt=True)}]
        update_date = _as_text(raw.get("update_date")) or now.strftime("%Y-%m-%d")

        return {
            "id": _as_text(raw.get("id")) or self._generate_id(),
            "title": title,
            "abstract": abstract,
            "authors": _as_text(raw.get("authors")),
            "categories": " ".join(_as_text(raw.get("categories")).replace(",", " ").split()),
            "versions": versions,
            "update_date": update_date,
            "doi": raw.get("doi") or None,
            "journal-ref": raw.get("journal-ref") or None,
        }

    def _prepare_records(self, raws: List[Dict[str, Any]], source: str) -> List[Dict[str, Any]]:
        # Validates every record BEFORE anything is written, so a bad file adds nothing.
        prepared = []
        for i, raw in enumerate(raws, start=1):
            label = f"{source}: record {i}" if len(raws) > 1 else source
            prepared.append(self._prepare_record(raw, label))
        return prepared

    def _prepare_manual(self, title: str, abstract: str, authors: str, categories: str,
                        arxiv_id: Optional[str]) -> List[Dict[str, Any]]:
        raw = {"id": arxiv_id, "title": title, "abstract": abstract, "authors": authors,
               "categories": categories or DEFAULT_CATEGORIES}
        return self._prepare_records([raw], "manual entry")

    def _prepare_text(self, path: PathLike) -> List[Dict[str, Any]]:
        path = Path(path)
        raw = read_text_record(path)
        raw["categories"] = DEFAULT_CATEGORIES
        return self._prepare_records([raw], path.name)

    def _prepare_json(self, path: PathLike) -> List[Dict[str, Any]]:
        path = Path(path)
        return self._prepare_records(read_json_records(path), path.name)

    # ----------------------------- the pipeline ---------------------------- #
    def _ingest(self, records: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Runs validated records through the full pipeline as ONE batch.
        Returns {"doc_ids": [...], "skipped_duplicates": int, "took_ms": float}.
        """
        t0 = time.perf_counter()
        # Pure CPU work first, outside the lock: if it fails nothing has been written yet.
        tokens_per_record = [tokenize_document(r["title"], r["abstract"], r["authors"]) for r in records]

        doc_ids: List[int] = []
        skipped = 0
        with self._ingest_lock:
            if self.doc_index.num_docs != self.forward_index.num_docs:
                raise RuntimeError(
                    f"Indexes out of sync: DocumentIndex has {self.doc_index.num_docs} documents but "
                    f"ForwardIndex has {self.forward_index.num_docs}. Rebuild the index before adding documents.")

            expected = self.forward_index.num_docs
            added: List[Tuple[int, List[Token]]] = []
            # One open bin/info file pair for the whole batch; the id map is saved and the shared
            # read handle closed ONCE afterwards (DocumentIndex.add_document would do both per document).
            try:
                with open(self.doc_index.bin_path, "ab") as bin_file, \
                     open(self.doc_index.info_path, "ab") as info_file:
                    info_file.seek(0, os.SEEK_END)   # tell() must report the real end of the file
                    for record, tokens in zip(records, tokens_per_record):
                        doc_id = self.doc_index._write_record(record, bin_file, info_file)
                        if doc_id is None:           # duplicate id: leave the lexicon and postings untouched
                            skipped += 1
                            continue
                        if doc_id != expected + len(added):
                            raise RuntimeError(f"Unexpected doc_id {doc_id}, expected {expected + len(added)}")
                        added.append((doc_id, tokens))
            finally:
                if added:                            # keep arxiv_id_map.json in step with the files, even on error
                    self.doc_index.save_id_map()
                self.doc_index.close()

            if added:
                self.lexicon.update_from_documents([tokens for _, tokens in added], save=True)
                docs_terms = self.forward_index.add_documents(added, self.lexicon, return_terms=True)
                self.barrels.add_documents(docs_terms)
                if self.trie is not None:
                    self._update_trie(tokens for _, tokens in added)
                doc_ids = [doc_id for doc_id, _ in added]
                self._added_since_merge += len(doc_ids)

        return {"doc_ids": doc_ids, "skipped_duplicates": skipped,
                "took_ms": round((time.perf_counter() - t0) * 1000, 2)}

    def _update_trie(self, token_lists) -> None:
        # Every word of the batch gets its new df, so new words appear and existing ones re-rank.
        words = {tok.word for tokens in token_lists for tok in tokens}
        for word in words:
            word_id = self.lexicon.get_word_id(word)
            if word_id is not None:
                self.trie.insert(word, self.lexicon.df[word_id])

    def maybe_merge(self, force: bool = False) -> Optional[Dict[str, Any]]:
        """
        Folds the barrels' delta log into the barrels once `merge_every` documents have been added
        since the last merge (or at once with force=True). Readers are not blocked.
        """
        with self._ingest_lock:
            pending = self._added_since_merge
        if pending == 0 or (pending < self.merge_every and not force):
            return None
        if self.barrels.num_barrels == 0:    # barrels were never built: nothing to merge into
            return None
        stats = self.barrels.merge_delta()
        with self._ingest_lock:
            self._added_since_merge = max(0, self._added_since_merge - pending)
        return stats

    # ----------------------------- synchronous API ------------------------- #
    def add_json_file(self, path: PathLike) -> Dict[str, Any]:
        # .json array, single .json object or .jsonl in the dataset format. All-or-nothing validation.
        return self._ingest(self._prepare_json(path))

    def add_text_file(self, path: PathLike) -> Dict[str, Any]:
        # .txt: first non-empty line = title, the rest = abstract.
        return self._ingest(self._prepare_text(path))

    def add_manual(self, title: str, abstract: str, authors: str = "", categories: str = DEFAULT_CATEGORIES,
                   arxiv_id: Optional[str] = None) -> Dict[str, Any]:
        # arxiv_id is optional; without it a "local-<timestamp>-<n>" id is generated.
        return self._ingest(self._prepare_manual(title, abstract, authors, categories, arxiv_id))

    # ----------------------------- asynchronous API ------------------------ #
    def add_json_file_async(self, path: PathLike) -> str:
        """
        Queues a JSON/JSONL file. The file is parsed and validated by the worker, so a bad file
        shows up as a failed job (see get_job_status), not as an exception here.
        """
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(f"No such file: {path}")
        return self._submit(lambda: self._ingest(self._prepare_json(path)))

    def add_text_file_async(self, path: PathLike) -> str:
        # One small document: validated immediately (ValueError), indexed by the worker.
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(f"No such file: {path}")
        records = self._prepare_text(path)
        return self._submit(lambda: self._ingest(records))

    def add_manual_async(self, title: str, abstract: str, authors: str = "",
                         categories: str = DEFAULT_CATEGORIES, arxiv_id: Optional[str] = None) -> str:
        # Validated immediately (ValueError), indexed by the worker.
        records = self._prepare_manual(title, abstract, authors, categories, arxiv_id)
        return self._submit(lambda: self._ingest(records))

    # ----------------------------- jobs & worker --------------------------- #
    def _submit(self, work: Callable[[], Dict[str, Any]]) -> str:
        with self._jobs_lock:
            self._job_counter += 1
            job_id = f"job-{int(time.time() * 1000)}-{self._job_counter}"
            self._jobs[job_id] = {"status": JOB_QUEUED, "doc_ids": [], "skipped_duplicates": 0,
                                  "took_ms": 0.0, "error": None, "_submitted": time.perf_counter()}
            while len(self._jobs) > MAX_JOBS_KEPT:      # forget the oldest finished jobs
                oldest = next(iter(self._jobs))
                if self._jobs[oldest]["status"] in (JOB_QUEUED, JOB_RUNNING):
                    break
                del self._jobs[oldest]
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._worker_loop, name="ingest-worker", daemon=True)
                self._worker.start()
        self._queue.put((job_id, work))
        return job_id

    def _update_job(self, job_id: str, **fields: Any) -> None:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.update(fields)

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                job_id, work = item
                self._update_job(job_id, status=JOB_RUNNING)
                try:
                    result = work()
                    with self._jobs_lock:
                        submitted = self._jobs[job_id]["_submitted"]
                    # took_ms is end to end: time in the queue plus indexing time.
                    self._update_job(job_id, status=JOB_DONE, doc_ids=result["doc_ids"],
                                     skipped_duplicates=result["skipped_duplicates"],
                                     took_ms=round((time.perf_counter() - submitted) * 1000, 2))
                except Exception as exc:  # noqa: BLE001 - any failure must end up in the job status
                    message = str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"
                    self._update_job(job_id, status=JOB_FAILED, error=message)
                try:   # the job is already reported as done; merging must never fail it
                    self.maybe_merge()
                    self.last_merge_error = None
                except Exception as exc:  # noqa: BLE001
                    self.last_merge_error = f"{type(exc).__name__}: {exc}"
            finally:
                self._queue.task_done()

    def get_job_status(self, job_id: str) -> Dict[str, Any]:
        """
        {"status": "queued|running|done|failed", "doc_ids": [...], "skipped_duplicates": int,
         "took_ms": float, "error": str | None}. Raises KeyError for an unknown job_id.
        """
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(f"Unknown job_id: {job_id}")
            return {k: (list(v) if isinstance(v, list) else v) for k, v in job.items() if not k.startswith("_")}

    def wait_for_job(self, job_id: str, timeout: float = 60.0) -> Dict[str, Any]:
        # Blocks until the job is done or failed (used by tests and the demo); TimeoutError otherwise.
        deadline = time.monotonic() + timeout
        while True:
            status = self.get_job_status(job_id)
            if status["status"] in (JOB_DONE, JOB_FAILED):
                return status
            if time.monotonic() > deadline:
                raise TimeoutError(f"Job {job_id} still {status['status']} after {timeout}s")
            time.sleep(0.01)

    def close(self) -> None:
        # Lets queued jobs finish, then stops the worker thread.
        worker = self._worker
        if worker is not None and worker.is_alive():
            self._queue.put(None)
            worker.join(timeout=60)


# --------------------------------------------------------------------------- #
# Demo: add one document to the existing index and prove it is searchable
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    try:
        from src.search import SearchEngine
    except ImportError:
        from search import SearchEngine

    parser = argparse.ArgumentParser(description="Add one manual document to an index and search for it.")
    parser.add_argument("--index-dir", default=str(Path(__file__).resolve().parent.parent / "index"),
                        help="index directory (default: <project>/index). NOTE: the document is really added.")
    args = parser.parse_args()
    index_dir = args.index_dir

    lex = Lexicon(index_dir=index_dir)
    lex.load()
    doc_idx = DocumentIndex(index_dir=index_dir)
    fwd = ForwardIndex(index_dir=index_dir)
    barrels = BarrelIndex(index_dir=index_dir)
    trie = AutocompleteTrie.from_lexicon(lex)
    ingestor = DocumentIngestor(doc_idx, lex, fwd, barrels, trie)
    print(f"Index at {index_dir}: {doc_idx.num_docs:,} documents, {len(lex):,} words\n")

    title = "Zorblax Hypergraph Annealing for Photonic Qubit Routing"
    abstract = ("We present zorblax, a hypergraph annealing method for routing photonic qubits across "
                "modular quantum processors. Our scheduler reduces swap overhead on benchmark circuits "
                "and scales to thousands of qubits while remaining robust to loss.")
    result = ingestor.add_manual(title, abstract, authors="Ada Lovelace, Alan Turing", categories="cs.ET quant-ph")
    if not result["doc_ids"]:
        raise SystemExit("Nothing added (duplicate).")
    doc_id = result["doc_ids"][0]
    print(f"Added doc_id={doc_id} in {result['took_ms']} ms (duplicates skipped: {result['skipped_duplicates']})")

    word_ids = [lex.get_word_id(w) for w in tokenize(title)]
    matches, source = barrels.find_matching_docs(word_ids)
    print(f"BarrelIndex.find_matching_docs({tokenize(title)}) -> {matches} from the {source} barrels; "
          f"contains new doc: {doc_id in matches}")

    engine = SearchEngine(index_dir=index_dir, lexicon=lex, doc_index=doc_idx, barrels=barrels, forward_index=fwd)
    query = "zorblax photonic qubit routing"
    found = engine.search(query)
    ids = [r["doc_id"] for r in found["results"]]
    print(f"SearchEngine.search({query!r}): {found['total']} result(s) in {found['took_ms']} ms; "
          f"doc {doc_id} ranked #{ids.index(doc_id) + 1}" if doc_id in ids else "NOT FOUND by search()")
    if found["results"]:
        top = found["results"][0]
        print(f"  top hit: [{top['score']}] {top['title']} ({top['year']}) {top['categories']}")
    print(f"Autocomplete 'zorb' -> {trie.suggest('zorb')}")
    ingestor.close()
