"""
Search & ranking over the barrelled inverted index.

Query flow
----------
1. The query is tokenized with the SAME tokenizer used for indexing (src/tokenizer.py), stopwords are
   dropped (unless the query is only stopwords) and every term is mapped to a word_id via the Lexicon.
2. For every query term ONE barrel read (BarrelIndex.get_posting_tuples) returns
   (doc_id, tf, title_tf, author_tf) for all documents containing it.
3. Each document gets a BM25F-style text score: title and author hits are weighted above abstract hits.
4. Multi-word queries (words need not be adjacent):
      * coverage: documents containing more of the query words are strongly preferred,
      * proximity: for the best candidates, the smallest window of positions that contains every
        matched query word is measured with a k-way sliding window; closer words -> higher score.
5. Metadata from doc_index.bin re-weights the text score:
      recency (first-version year), publication status (DOI / journal-ref),
      revision count (number of versions) and category match with the query.
6. Results are sorted, paginated and only the documents on the requested page are read from
   doc_info.jsonl (1 seek each) to build titles and snippets.

Everything is read from files (no database), and only small per-document numeric arrays
(~25 bytes/doc, < 2 MB for 75,000 papers) are kept in RAM for scoring.
"""

import heapq
import json
import math
import os
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    from src.tokenizer import tokenize
    from src.lexicon import Lexicon
    from src.doc_index import DocumentIndex, RECORD_SIZE, CS_CATEGORIES
    from src.forward_index import ForwardIndex
    from src.barrels import BarrelIndex
    from src.semantic import SemanticExpander
except ImportError:
    from tokenizer import tokenize
    from lexicon import Lexicon
    from doc_index import DocumentIndex, RECORD_SIZE, CS_CATEGORIES
    from forward_index import ForwardIndex
    from barrels import BarrelIndex
    from semantic import SemanticExpander

# ----------------------------- ranking constants ----------------------------- #
BM25_K1 = 1.2               # term-frequency saturation
BM25_B = 0.75               # document-length normalisation
TITLE_WEIGHT = 3.0          # a title hit counts as 1 + 3 = 4 abstract hits
AUTHOR_WEIGHT = 1.5         # an author-name hit counts as 1 + 1.5 abstract hits

RECENCY_WEIGHT = 0.15       # newest paper gets up to +15%
PUBLISHED_WEIGHT = 0.08     # has DOI or journal-ref: +8%
REVISION_WEIGHT = 0.04      # actively revised (up to 5 versions): up to +4%
CATEGORY_WEIGHT = 0.10      # paper's category matches the query topic: +10%

COVERAGE_EXPONENT = 2.0     # score *= (matched_terms / query_terms) ** 2
PROXIMITY_WEIGHT = 0.6      # exact adjacent phrase: +60%
PROXIMITY_CANDIDATES = 100  # proximity is computed only for the best N candidates

SNIPPET_WORDS = 40
CACHE_SIZE = 128

# Same binary layout as doc_index.bin ("<QIIIHHQBBI", 38 bytes, little-endian, no padding)
DOC_RECORD_DTYPE = np.dtype([
    ("info_offset", "<u8"), ("info_length", "<u4"), ("created_ts", "<u4"), ("updated_ts", "<u4"),
    ("num_versions", "<u2"), ("doc_len", "<u2"), ("cat_mask", "<u8"),
    ("pub_flag", "u1"), ("status", "u1"), ("checksum", "<u4"),
])
assert DOC_RECORD_DTYPE.itemsize == RECORD_SIZE

# Query words that signal a topic -> arXiv category (used for the category-match ranking signal)
CATEGORY_KEYWORDS: Dict[str, Sequence[str]] = {
    "cs.AI": ("intelligence", "agent", "agents", "reasoning", "planning", "knowledge"),
    "cs.CL": ("language", "nlp", "linguistic", "translation", "text", "speech", "llm"),
    "cs.CR": ("security", "cryptography", "privacy", "attack", "attacks", "malware", "encryption"),
    "cs.CV": ("vision", "image", "images", "video", "segmentation", "detection", "visual"),
    "cs.DB": ("database", "databases", "sql", "query", "queries", "transaction"),
    "cs.DC": ("distributed", "parallel", "cloud", "cluster", "consensus", "gpu"),
    "cs.DS": ("algorithm", "algorithms", "data", "structures", "graph", "sorting", "approximation"),
    "cs.GT": ("game", "games", "equilibrium", "auction", "mechanism"),
    "cs.HC": ("human", "interaction", "user", "usability", "interface"),
    "cs.IR": ("retrieval", "search", "recommendation", "recommender", "ranking"),
    "cs.IT": ("information", "coding", "channel", "capacity", "entropy"),
    "cs.LG": ("learning", "machine", "training", "neural", "deep", "reinforcement"),
    "cs.LO": ("logic", "verification", "proof", "semantics"),
    "cs.NE": ("neural", "evolutionary", "genetic", "spiking"),
    "cs.NI": ("network", "networks", "networking", "wireless", "routing", "5g"),
    "cs.PL": ("programming", "compiler", "type", "types", "language"),
    "cs.RO": ("robot", "robots", "robotics", "robotic", "manipulation", "navigation"),
    "cs.SE": ("software", "testing", "bugs", "code", "engineering"),
    "cs.SY": ("control", "controller", "systems", "dynamical"),
    "cs.CC": ("complexity", "np", "hardness"),
}
_CAT_BIT = {cat: i for i, cat in enumerate(CS_CATEGORIES)}
_KEYWORD_TO_MASK: Dict[str, int] = {}
for _cat, _words in CATEGORY_KEYWORDS.items():
    if _cat in _CAT_BIT:
        for _w in _words:
            _KEYWORD_TO_MASK[_w] = _KEYWORD_TO_MASK.get(_w, 0) | (1 << _CAT_BIT[_cat])

_SECONDS_PER_YEAR = 365.2425 * 24 * 3600
# Real arXiv ids: new style 2503.16286(v2) or old style cs/0102003. Locally added docs ("local-...") get no link.
_ARXIV_ID_RE = re.compile(r"^(\d{4}\.\d{4,5}|[a-z\-]+(\.[A-Z]{2})?/\d{7})(v\d+)?$")
# LaTeX leftovers in author names, e.g. Bj{\o}rk -> Bjork, Schr\"odinger -> Schrodinger
_LATEX_AUTHOR_RE = re.compile(r"\\(?:[\"'`^~=.]|[Hcuvkdb](?=\{))?\{?\\?([a-zA-Z])\}?")


def _clean_authors(authors: str) -> str:
    return _LATEX_AUTHOR_RE.sub(r"\1", authors).replace("{", "").replace("}", "")


def _ts_to_year(ts: int) -> Optional[int]:
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).year


def min_window(position_lists: List[List[int]]) -> int:
    """
    Smallest span (max_pos - min_pos + 1) of positions that contains at least one position from
    EVERY list. k-way merge with a min-heap: O(P log k) for P positions over k query words.
    """
    lists = [sorted(p) for p in position_lists if p]
    if not lists:
        return 0
    if len(lists) == 1:
        return 1
    heap = [(lst[0], i, 0) for i, lst in enumerate(lists)]
    heapq.heapify(heap)
    current_max = max(lst[0] for lst in lists)
    best = current_max - heap[0][0] + 1
    while True:
        pos, i, j = heapq.heappop(heap)
        best = min(best, current_max - pos + 1)
        if j + 1 >= len(lists[i]):
            return best
        nxt = lists[i][j + 1]
        current_max = max(current_max, nxt)
        heapq.heappush(heap, (nxt, i, j + 1))


class SearchEngine:
    """
    Ranked single-word, multi-word (and, when an expander is attached, semantic) search.
    All index objects can be passed in so the API process shares ONE instance of each.
    """

    def __init__(self, index_dir: str = "index", lexicon: Optional[Lexicon] = None,
                 doc_index: Optional[DocumentIndex] = None, barrels: Optional[BarrelIndex] = None,
                 forward_index: Optional[ForwardIndex] = None, expander: Any = None):
        self.index_dir = Path(index_dir)
        if lexicon is None:
            lexicon = Lexicon(str(self.index_dir))
            lexicon.load()
        self.lexicon = lexicon
        self.doc_index = doc_index if doc_index is not None else DocumentIndex(str(self.index_dir))
        self.barrels = barrels if barrels is not None else BarrelIndex(str(self.index_dir))
        self.forward = forward_index if forward_index is not None else ForwardIndex(str(self.index_dir))
        # Semantic expander: use the one passed in, else load it if embeddings were built
        if expander is None and SemanticExpander.available(str(self.index_dir)):
            expander = SemanticExpander(str(self.index_dir), self.lexicon)
        self.expander = expander

        # Own read-only file descriptors for doc records, so result building never shares a file
        # handle with DocumentIndex.add_document (which closes its handle) during live adds.
        self._bin_fd: Optional[int] = None
        self._info_fd: Optional[int] = None

        self._lock = threading.RLock()
        self._cache: "OrderedDict[tuple, Tuple[np.ndarray, np.ndarray]]" = OrderedDict()
        self._num_loaded = 0
        self._load_doc_arrays()

    def close(self) -> None:
        """Close read-only file descriptors owned by this SearchEngine."""
        with self._lock:
            for attr in ("_bin_fd", "_info_fd"):
                fd = getattr(self, attr)
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    setattr(self, attr, None)

    # --------------------------- per-document arrays --------------------------- #
    def _load_doc_arrays(self) -> None:
        # Reads doc_index.bin once into compact numpy arrays used for vectorised scoring.
        bin_path = self.index_dir / "doc_index.bin"
        records = np.fromfile(bin_path, dtype=DOC_RECORD_DTYPE) if bin_path.exists() \
            else np.zeros(0, dtype=DOC_RECORD_DTYPE)
        doc_len = np.maximum(records["doc_len"].astype(np.float32), 1.0)
        created = records["created_ts"].astype(np.float64)
        years = np.where(created > 0, 1970.0 + created / _SECONDS_PER_YEAR, np.nan)
        valid = years[~np.isnan(years)]
        y_min, y_max = (float(valid.min()), float(valid.max())) if valid.size else (0.0, 1.0)
        recency = np.nan_to_num((years - y_min) / max(y_max - y_min, 1e-9), nan=0.0).astype(np.float32)
        published = ((records["pub_flag"] & 3) > 0).astype(np.float32)
        revisions = (np.clip(records["num_versions"].astype(np.float32) - 1.0, 0.0, 4.0) / 4.0)
        # Static metadata multiplier, computed once per document
        meta_mult = (1.0 + RECENCY_WEIGHT * recency + PUBLISHED_WEIGHT * published
                     + REVISION_WEIGHT * revisions).astype(np.float32)
        active = records["status"] == 1
        ts = np.where(records["created_ts"] > 0, records["created_ts"], records["updated_ts"]).astype("datetime64[s]")
        year_arr = np.where(ts.astype(np.int64) > 0, ts.astype("datetime64[Y]").astype(np.int64) + 1970, 0)

        with self._lock:
            self.num_docs = int(records.shape[0])
            self.doc_len = doc_len
            self.avg_doc_len = float(doc_len.mean()) if self.num_docs else 1.0
            self.cat_mask = records["cat_mask"].astype(np.uint64)
            self.meta_mult = meta_mult
            self.active = active
            self.years = year_arr.astype(np.int32)
            self._num_loaded = self.num_docs
            self._cache.clear()

    def _refresh_if_grown(self) -> None:
        # Documents added dynamically append to doc_index.bin; reload the small arrays when it grows.
        bin_path = self.index_dir / "doc_index.bin"
        try:
            n = os.path.getsize(bin_path) // RECORD_SIZE
        except OSError:
            return
        if n != self._num_loaded:
            self._load_doc_arrays()

    # ------------------------------- query parsing ------------------------------ #
    def parse_query(self, query: str) -> Tuple[List[str], List[str]]:
        # Returns (known_terms, unknown_terms) in query order, deduplicated.
        words = tokenize(query, remove_stopwords=True) or tokenize(query)
        known, unknown, seen = [], [], set()
        for w in words:
            if w in seen:
                continue
            seen.add(w)
            (known if self.lexicon.get_word_id(w) is not None else unknown).append(w)
        return known, unknown

    def _query_category_mask(self, words: Sequence[str]) -> int:
        mask = 0
        for w in words:
            mask |= _KEYWORD_TO_MASK.get(w, 0)
        return mask

    # --------------------------------- scoring ---------------------------------- #
    def _rank(self, weighted_terms: Dict[str, float], query_words: Sequence[str],
              year_from: Optional[int], year_to: Optional[int],
              category: Optional[str]) -> Tuple[np.ndarray, np.ndarray]:
        """
        Scores every document that contains at least one query term.
        weighted_terms: word -> weight (1.0 for typed words, < 1.0 for semantic expansions).
        Returns (doc_ids, scores) sorted by score descending.
        """
        n = self.num_docs
        scores = np.zeros(n, dtype=np.float32)
        matched = np.zeros(n, dtype=np.float32)          # how many ORIGINAL query words each doc has
        original = set(query_words)
        num_original = max(1, len(original))
        k1, b, avgdl = BM25_K1, BM25_B, self.avg_doc_len

        for word, weight in weighted_terms.items():
            wid = self.lexicon.get_word_id(word)
            if wid is None:
                continue
            tuples = self.barrels.get_posting_tuples(wid)
            if not tuples:
                continue
            arr = np.asarray(tuples, dtype=np.int64)
            arr = arr[arr[:, 0] < n]                      # ignore docs not yet in doc_index arrays
            if arr.size == 0:
                continue
            docs = arr[:, 0]
            tf, title_tf, author_tf = arr[:, 1], arr[:, 2], arr[:, 3]
            tf_w = (tf + TITLE_WEIGHT * title_tf + AUTHOR_WEIGHT * author_tf).astype(np.float32)
            norm = k1 * (1.0 - b + b * self.doc_len[docs] / avgdl)
            idf = self.lexicon.idf(wid, n)
            scores[docs] += weight * idf * (tf_w * (k1 + 1.0)) / (tf_w + norm)
            if word in original:
                matched[docs] += 1.0

        candidates = np.nonzero(scores > 0)[0]
        if candidates.size == 0:
            return candidates, scores[candidates]
        candidates = candidates[self.active[candidates]]

        # ---- filters ---- #
        if category:
            bit = _CAT_BIT.get(category)
            if bit is None:
                return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float32)
            candidates = candidates[(self.cat_mask[candidates] & np.uint64(1 << bit)) != 0]
        if year_from or year_to:
            years = self.years[candidates]
            keep = np.ones(candidates.size, dtype=bool)
            if year_from:
                keep &= years >= year_from
            if year_to:
                keep &= years <= year_to
            candidates = candidates[keep]

        cand_scores = scores[candidates]

        # ---- coverage: prefer documents containing more of the query words ---- #
        if num_original > 1:
            coverage = np.maximum(matched[candidates], 0.5) / num_original
            cand_scores = cand_scores * np.power(coverage, COVERAGE_EXPONENT)

        # ---- metadata: recency, publication status, revisions, category match ---- #
        cand_scores = cand_scores * self.meta_mult[candidates]
        q_mask = self._query_category_mask(query_words)
        if q_mask:
            cat_hit = (self.cat_mask[candidates] & np.uint64(q_mask)) != 0
            cand_scores = cand_scores * (1.0 + CATEGORY_WEIGHT * cat_hit.astype(np.float32))

        order = np.argsort(-cand_scores, kind="stable")
        doc_ids, final = candidates[order], cand_scores[order]

        # ---- proximity: re-rank the best candidates by how close the query words appear ---- #
        if num_original > 1 and doc_ids.size > 1:
            doc_ids, final = self._apply_proximity(doc_ids, final, list(original))
        return doc_ids, final

    def _apply_proximity(self, doc_ids: np.ndarray, scores: np.ndarray,
                         words: List[str]) -> Tuple[np.ndarray, np.ndarray]:
        word_ids = {self.lexicon.get_word_id(w) for w in words}
        word_ids.discard(None)
        top = min(PROXIMITY_CANDIDATES, doc_ids.size)
        boosted = scores[:top].copy()
        for i in range(top):
            doc = int(doc_ids[i])
            if doc >= self.forward.num_docs:
                continue
            hits = self.forward.get_document_hits(doc)
            pos_lists = [t["positions"] for t in hits["terms"] if t["word_id"] in word_ids]
            if len(pos_lists) < 2:
                continue
            window = min_window(pos_lists)
            closeness = len(pos_lists) / max(window, len(pos_lists))  # 1.0 = adjacent words
            boosted[i] *= 1.0 + PROXIMITY_WEIGHT * closeness
        scores = scores.copy()
        scores[:top] = boosted
        order = np.argsort(-scores, kind="stable")
        return doc_ids[order], scores[order]

    # ------------------------------- result building ------------------------------ #
    def _read_doc(self, doc_id: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        # (display info, ranking record) for one doc: 2 positioned reads (os.pread when available)
        bin_path, info_path = self.index_dir / "doc_index.bin", self.index_dir / "doc_info.jsonl"
        if hasattr(os, "pread"):
            if self._bin_fd is None or self._info_fd is None:
                with self._lock:
                    if self._bin_fd is None:
                        self._bin_fd = os.open(bin_path, os.O_RDONLY)
                    if self._info_fd is None:
                        self._info_fd = os.open(info_path, os.O_RDONLY)
            raw = os.pread(self._bin_fd, RECORD_SIZE, doc_id * RECORD_SIZE)
            rec = np.frombuffer(raw, dtype=DOC_RECORD_DTYPE)[0]
            info_raw = os.pread(self._info_fd, int(rec["info_length"]), int(rec["info_offset"]))
        else:  # Windows: open per call (still only 2 small reads)
            with open(bin_path, "rb") as f:
                f.seek(doc_id * RECORD_SIZE)
                rec = np.frombuffer(f.read(RECORD_SIZE), dtype=DOC_RECORD_DTYPE)[0]
            with open(info_path, "rb") as f:
                f.seek(int(rec["info_offset"]))
                info_raw = f.read(int(rec["info_length"]))
        meta = {"created_ts": int(rec["created_ts"]), "updated_ts": int(rec["updated_ts"])}
        return json.loads(info_raw.decode("utf-8")), meta

    @staticmethod
    def _snippet(abstract: str, terms: Sequence[str]) -> str:
        words = abstract.split()
        if len(words) <= SNIPPET_WORDS:
            return abstract
        targets = set(terms)
        first_hit = 0
        for i, w in enumerate(words):
            if any(t in targets for t in tokenize(w)):
                first_hit = i
                break
        start = max(0, min(first_hit - SNIPPET_WORDS // 4, len(words) - SNIPPET_WORDS))
        text = " ".join(words[start:start + SNIPPET_WORDS])
        return ("… " if start > 0 else "") + text + (" …" if start + SNIPPET_WORDS < len(words) else "")

    def _build_result(self, doc_id: int, score: float, terms: Sequence[str]) -> Dict[str, Any]:
        info, meta = self._read_doc(doc_id)
        arxiv_id = info.get("id", "")
        return {
            "doc_id": doc_id,
            "arxiv_id": arxiv_id,
            "title": info.get("title", ""),
            "authors": _clean_authors(info.get("authors", "")),
            "abstract_snippet": self._snippet(info.get("abstract", ""), terms),
            "categories": info.get("categories", "").split(),
            "year": _ts_to_year(meta.get("created_ts") or meta.get("updated_ts") or 0),
            "score": round(float(score), 4),
            "url": f"https://arxiv.org/abs/{arxiv_id}" if _ARXIV_ID_RE.match(arxiv_id) else None,
            "doi": info.get("doi"),
            "journal_ref": info.get("journal-ref"),
        }

    # --------------------------------- public API -------------------------------- #
    def search(self, query: str, page: int = 1, page_size: int = 10, semantic: bool = False,
               year_from: Optional[int] = None, year_to: Optional[int] = None,
               category: Optional[str] = None) -> Dict[str, Any]:
        t0 = time.perf_counter()
        page = max(1, int(page))
        page_size = max(1, min(100, int(page_size)))
        self._refresh_if_grown()

        known, unknown = self.parse_query(query)
        weighted: Dict[str, float] = {w: 1.0 for w in known}
        expanded: List[str] = []
        if semantic and self.expander is not None and known:
            for word, weight in self.expander.expand(known).items():
                if word not in weighted and self.lexicon.get_word_id(word) is not None:
                    weighted[word] = weight
                    expanded.append(word)

        key = (tuple(sorted(weighted.items())), year_from, year_to, category,
               self.num_docs, self.barrels.delta_posting_count())
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
        if cached is None:
            doc_ids, scores = self._rank(weighted, known, year_from, year_to, category) if weighted \
                else (np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float32))
            with self._lock:
                self._cache[key] = (doc_ids, scores)
                if len(self._cache) > CACHE_SIZE:
                    self._cache.popitem(last=False)
        else:
            doc_ids, scores = cached

        start = (page - 1) * page_size
        highlight = known + expanded
        results = [self._build_result(int(d), float(s), highlight)
                   for d, s in zip(doc_ids[start:start + page_size], scores[start:start + page_size])]

        return {
            "query": query,
            "terms": known,
            "unknown_terms": unknown,
            "expanded_terms": expanded,
            "total": int(doc_ids.size),
            "page": page,
            "page_size": page_size,
            "total_pages": math.ceil(doc_ids.size / page_size) if doc_ids.size else 0,
            "took_ms": round((time.perf_counter() - t0) * 1000, 2),
            "results": results,
        }


if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    engine = SearchEngine(index_dir=str(project_root / "index"))
    print(f"Loaded search engine over {engine.num_docs:,} documents, {len(engine.lexicon):,} words.\n")

    print(f"Semantic expansion: {'on' if engine.expander else 'off (run src/semantic.py --glove ...)'}\n")
    for q in ("graph", "neural networks", "reinforcement learning robot",
              "convolutional neural network image classification", "quantum error correction codes"):
        res = engine.search(q, page=1, page_size=3)
        print(f"{q!r}: {res['total']:,} results in {res['took_ms']} ms (terms={res['terms']})")
        for r in res["results"]:
            print(f"   [{r['score']:.3f}] ({r['year']}) {r['title'][:90]}")
        print()

    if engine.expander:
        for q in ("car accident", "image recognition"):
            res = engine.search(q, page_size=3, semantic=True)
            print(f"semantic {q!r}: +{res['expanded_terms']} -> {res['total']:,} results in {res['took_ms']} ms")
            for r in res["results"]:
                print(f"   [{r['score']:.3f}] {r['title'][:90]}")
