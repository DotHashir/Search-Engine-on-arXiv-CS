"""
FastAPI backend for the arXiv CS search engine.

Run from the project root, with ONE worker:

    uvicorn api.main:app --port 8000

IMPORTANT - single worker only. The index objects (Lexicon, DocumentIndex, ForwardIndex, BarrelIndex,
AutocompleteTrie, SearchEngine, DocumentIngestor) are loaded once, in this process, and shared by
every request. Documents added through /api/add/* are visible to searches in that same process
immediately, and the background ingest worker, job table and autocomplete Trie also live in memory.
Do NOT use `--workers N` (N > 1): each worker process would keep its own copy, so uploads would only
show up in the worker that handled them.

Environment:
    INDEX_DIR   directory holding the built index (default: <project>/index)

If frontend/dist exists (after `npm run build`), it is served at "/" so one server provides both the
website and the API.

Endpoints
---------
GET  /api/search?q=...&page=1&page_size=10&semantic=false&year_from=&year_to=&category=
GET  /api/autocomplete?prefix=...             -> {"suggestions": [...], "took_ms": float}   (max 5)
GET  /api/document/{doc_id}
POST /api/add/json     (multipart file: .json array/object or .jsonl)   -> {"job_id": str}
POST /api/add/text     (multipart file: .txt, first line = title)       -> {"job_id": str}
POST /api/add/manual   (JSON body: title, abstract, authors, categories) -> {"job_id": str}
GET  /api/add/status/{job_id}                 -> {"status", "doc_ids", "took_ms", "error", ...}
GET  /api/health
"""

import os
import shutil
import sys
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:   # lets `uvicorn api.main:app` work from any working directory
    sys.path.insert(0, str(PROJECT_ROOT))

from src.autocomplete import AutocompleteTrie
from src.barrels import BarrelIndex
from src.doc_index import DocumentIndex
from src.forward_index import ForwardIndex
from src.ingest import DocumentIngestor
from src.lexicon import Lexicon
from src.search import SearchEngine, _ARXIV_ID_RE, _clean_authors

MAX_UPLOAD_BYTES = 20 * 1024 * 1024          # 20 MB
JSON_EXTENSIONS = (".json", ".jsonl")
TEXT_EXTENSIONS = (".txt",)
AUTOCOMPLETE_MAX = 5
CORS_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]

# Files that must exist for the engine to start (everything the build scripts create)
REQUIRED_INDEX_FILES = ("doc_index.bin", "doc_info.jsonl", "arxiv_id_map.json", "lexicon.jsonl",
                        "forward_index.bin", "forward_offsets.bin", "barrels/barrels_meta.json")
BUILD_HINT = ("Build it first, from the project root:\n"
              "    python scripts/build_all.py          # 1,000-paper sample\n"
              "    python scripts/build_all.py --full   # all 75,000 papers")


def resolve_index_dir() -> Path:
    return Path(os.environ.get("INDEX_DIR") or (PROJECT_ROOT / "index")).resolve()


def check_index_dir(index_dir: Path) -> None:
    # Fails with an actionable message instead of a stack trace deep inside a loader.
    if not index_dir.is_dir():
        raise RuntimeError(f"Index folder not found: {index_dir}. {BUILD_HINT}")
    missing = [name for name in REQUIRED_INDEX_FILES if not (index_dir / name).exists()]
    if missing:
        raise RuntimeError(f"Index folder {index_dir} is incomplete (missing: {', '.join(missing)}). {BUILD_HINT}")


def serialize_doc_index_reads(doc_index: DocumentIndex) -> None:
    """
    DocumentIndex keeps ONE shared file handle for get_ranking_metadata() (seek + read), and
    close() resets it. FastAPI handles requests on a thread pool, so two threads could interleave
    their seek/read and get another document's record. This makes those two calls mutually exclusive
    for the shared instance (search and the ingestor call them through the instance).
    """
    lock = threading.RLock()
    read_metadata, close = doc_index.get_ranking_metadata, doc_index.close

    def locked_read_metadata(doc_id: int):
        with lock:
            return read_metadata(doc_id)

    def locked_close() -> None:
        with lock:
            close()

    doc_index.get_ranking_metadata = locked_read_metadata
    doc_index.close = locked_close


class UploadTracker:
    """Keeps uploaded files on disk until the background job that reads them has finished."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="arxiv_uploads_"))
        self._pending: Dict[str, Path] = {}
        self._lock = threading.Lock()

    def new_path(self, suffix: str) -> Path:
        fd, name = tempfile.mkstemp(suffix=suffix, dir=self.dir)
        os.close(fd)
        return Path(name)

    def track(self, job_id: str, path: Path) -> None:
        with self._lock:
            self._pending[job_id] = path

    def sweep(self, ingestor: DocumentIngestor) -> None:
        # Deletes the files of jobs that are done or failed.
        with self._lock:
            items = list(self._pending.items())
        for job_id, path in items:
            try:
                state = ingestor.get_job_status(job_id)["status"]
            except KeyError:
                state = "done"
            if state in ("done", "failed"):
                path.unlink(missing_ok=True)
                with self._lock:
                    self._pending.pop(job_id, None)

    def cleanup(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    index_dir = resolve_index_dir()
    check_index_dir(index_dir)
    d = str(index_dir)

    lexicon = Lexicon(d)
    lexicon.load()
    doc_index = DocumentIndex(d)
    forward = ForwardIndex(d)
    barrels = BarrelIndex(d)
    if doc_index.num_docs != forward.num_docs:
        raise RuntimeError(f"Index in {index_dir} is inconsistent: {doc_index.num_docs} documents in the "
                           f"document index but {forward.num_docs} in the forward index. {BUILD_HINT}")
    serialize_doc_index_reads(doc_index)

    trie = AutocompleteTrie.from_lexicon(lexicon)
    engine = SearchEngine(index_dir=d, lexicon=lexicon, doc_index=doc_index, barrels=barrels, forward_index=forward)
    ingestor = DocumentIngestor(doc_index, lexicon, forward, barrels, trie)

    app.state.index_dir = index_dir
    app.state.lexicon, app.state.doc_index, app.state.barrels = lexicon, doc_index, barrels
    app.state.trie, app.state.engine, app.state.ingestor = trie, engine, ingestor
    app.state.uploads = UploadTracker()
    try:
        yield
    finally:
        ingestor.close()            # finishes queued jobs and runs the final merge check
        app.state.uploads.cleanup()
        engine.close()
        doc_index.close()
        barrels.close()


app = FastAPI(title="arXiv CS Search Engine", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _optional_int(name: str, value: Optional[str]) -> Optional[int]:
    # The frontend sends empty values ("year_from=&year_to="), which must mean "no filter".
    if value is None or not value.strip():
        return None
    try:
        return int(value)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{name} must be an integer year") from None


def _year(ts: int) -> Optional[int]:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).year if ts else None


def _save_upload(upload: UploadFile, allowed: tuple, uploads: UploadTracker) -> Path:
    # Streams the upload to a temp file, enforcing the extension and the 20 MB limit.
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in allowed:
        raise HTTPException(status_code=400,
                            detail=f"Unsupported file type {suffix or '(none)'!r}; expected {' or '.join(allowed)}")
    path = uploads.new_path(suffix)
    size = 0
    try:
        with open(path, "wb") as out:
            while True:
                chunk = upload.file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="File too large (limit is 20 MB)")
                out.write(chunk)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    if size == 0:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="The uploaded file is empty")
    return path


def _submit_file(submit, upload: UploadFile, allowed: tuple) -> Dict[str, str]:
    uploads: UploadTracker = app.state.uploads
    uploads.sweep(app.state.ingestor)
    path = _save_upload(upload, allowed, uploads)
    try:
        job_id = submit(path)
    except (ValueError, FileNotFoundError) as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from None
    uploads.track(job_id, path)
    return {"job_id": job_id}


class ManualDocument(BaseModel):
    # Missing/empty title or abstract are reported by the ingestor as a 400 with a clear message.
    title: str = Field("", max_length=1000)
    abstract: str = Field("", max_length=50000)
    authors: str = Field("", max_length=5000)
    categories: Union[str, List[str]] = Field("cs.IR", max_length=500)


# --------------------------------------------------------------------------- #
# routes
# --------------------------------------------------------------------------- #
@app.get("/api/search")
def search(q: str = Query(..., min_length=1, max_length=200),
           page: int = Query(1, ge=1),
           page_size: int = Query(10, ge=1, le=50),
           semantic: bool = False,
           year_from: Optional[str] = None,
           year_to: Optional[str] = None,
           category: Optional[str] = None) -> Dict[str, Any]:
    return app.state.engine.search(
        q, page=page, page_size=page_size, semantic=semantic,
        year_from=_optional_int("year_from", year_from),
        year_to=_optional_int("year_to", year_to),
        category=(category or "").strip() or None,
    )


@app.get("/api/autocomplete")
def autocomplete(prefix: str = Query(..., max_length=100)) -> Dict[str, Any]:
    t0 = time.perf_counter()
    suggestions = app.state.trie.suggest(prefix, AUTOCOMPLETE_MAX)
    return {"suggestions": suggestions, "took_ms": round((time.perf_counter() - t0) * 1000, 3)}


@app.get("/api/document/{doc_id}")
def get_document(doc_id: int) -> Dict[str, Any]:
    doc_index: DocumentIndex = app.state.doc_index
    if doc_id < 0 or doc_id >= doc_index.num_docs:
        raise HTTPException(status_code=404, detail=f"Document {doc_id} not found")
    info = doc_index.get_document_info(doc_id)
    meta = info.get("ranking_meta", {})
    if meta.get("status") != 1:
        raise HTTPException(status_code=404, detail=f"Document {doc_id} not found")
    arxiv_id = info.get("id", "")
    return {
        "doc_id": doc_id,
        "arxiv_id": arxiv_id,
        "title": info.get("title", ""),
        "authors": _clean_authors(info.get("authors", "")),
        "abstract": info.get("abstract", ""),
        "categories": info.get("categories", "").split(),
        "year": _year(meta.get("created_ts") or meta.get("updated_ts") or 0),
        "url": f"https://arxiv.org/abs/{arxiv_id}" if _ARXIV_ID_RE.match(arxiv_id) else None,
        "doi": info.get("doi"),
        "journal_ref": info.get("journal-ref"),
    }


@app.post("/api/add/json")
def add_json(file: UploadFile = File(...)) -> Dict[str, str]:
    return _submit_file(app.state.ingestor.add_json_file_async, file, JSON_EXTENSIONS)


@app.post("/api/add/text")
def add_text(file: UploadFile = File(...)) -> Dict[str, str]:
    return _submit_file(app.state.ingestor.add_text_file_async, file, TEXT_EXTENSIONS)


@app.post("/api/add/manual")
def add_manual(doc: ManualDocument = Body(...)) -> Dict[str, str]:
    categories = doc.categories if isinstance(doc.categories, str) else " ".join(doc.categories)
    try:
        job_id = app.state.ingestor.add_manual_async(doc.title, doc.abstract, doc.authors, categories)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"job_id": job_id}


@app.get("/api/add/status/{job_id}")
def add_status(job_id: str) -> Dict[str, Any]:
    ingestor: DocumentIngestor = app.state.ingestor
    app.state.uploads.sweep(ingestor)
    try:
        return ingestor.get_job_status(job_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown job_id: {job_id}") from None


@app.get("/api/health")
def health() -> Dict[str, Any]:
    state = app.state
    return {
        "status": "ok",
        "documents": state.doc_index.num_docs,
        "words": len(state.lexicon),
        "semantic": state.engine.expander is not None,
        "barrels": state.barrels.num_barrels,
    }


# The built website (npm run build) is served at "/", registered AFTER the /api routes so they win.
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")
