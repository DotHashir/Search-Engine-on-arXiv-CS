"""
Barrels: the inverted index split into small, independently loadable chunks
(Brin & Page, "The Anatomy of a Large-Scale Hypertextual Web Search Engine", Sec. 4.2.6-4.2.7, 4.4, 4.5).

Design summary
--------------
* The word_id space (0..V-1, alphabetical) is cut into contiguous ranges. Each range is one barrel.
  Ranges are chosen so every barrel holds roughly the same number of posting BYTES (size-balanced),
  so no barrel is much bigger than the others even though word frequencies are very skewed (Zipf).
* Two barrel sets, as in the paper:
    - "full"  barrels: every posting of every word
    - "short" barrels: only postings where the word occurs in the TITLE (title_tf > 0)
  Search checks the short set first and falls back to the full set (see find_matching_docs).
* Each barrel is two files: <kind>_barrel_NNN.bin (postings) and <kind>_offsets_NNN.bin
  (one 16-byte entry per word: offset, byte_len, df). A word is found with
  barrel_of(word_id) -> local index -> ONE pread() of exactly that word's postings.
* Only the tiny per-barrel offset tables of recently used barrels live in RAM (LRU cache);
  the posting data itself is never loaded wholesale.
* Posting byte format is identical to inverted_index.py, so the existing unpackers are reused.
* Dynamic content: new documents go to an append-only delta log (RAM + disk). Readers see
  base postings + delta postings. merge_delta() folds the delta into the affected barrels only,
  without blocking readers.

Files (inside <index_dir>/barrels/):
    barrels_meta.json, full_barrel_NNN.bin, full_offsets_NNN.bin,
    short_barrel_NNN.bin, short_offsets_NNN.bin, barrels_delta.bin
"""

import bisect
import json
import os
import shutil
import struct
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

try:
    from src.inverted_index import (
        InvertedIndex, OFFSET_FORMAT, OFFSET_SIZE,
        POSTING_HEADER_FORMAT, POSTING_HEADER_SIZE,
        DELTA_HEADER_FORMAT, DELTA_HEADER_SIZE,
    )
except ImportError:
    from inverted_index import (
        InvertedIndex, OFFSET_FORMAT, OFFSET_SIZE,
        POSTING_HEADER_FORMAT, POSTING_HEADER_SIZE,
        DELTA_HEADER_FORMAT, DELTA_HEADER_SIZE,
    )

META_VERSION = 1
KIND_FULL = "full"
KIND_SHORT = "short"

_POSTING_HDR = struct.Struct(POSTING_HEADER_FORMAT)
_OFFSET_ENTRY = struct.Struct(OFFSET_FORMAT)


# --------------------------------------------------------------------------- #
# Small helpers on raw posting buffers
# --------------------------------------------------------------------------- #
def _count_postings(raw: Union[bytes, bytearray]) -> int:
    # Counts postings in a contiguous posting buffer by walking the headers.
    cursor, n, count = 0, len(raw), 0
    unpack = _POSTING_HDR.unpack_from
    while cursor < n:
        num_pos = unpack(raw, cursor)[4]
        cursor += POSTING_HEADER_SIZE + num_pos * 2
        count += 1
    return count


def _filter_short(raw: Union[bytes, bytearray]) -> Tuple[bytes, int]:
    # Keeps only postings with title_tf > 0 (title hits). Returns (bytes, posting_count).
    out: List[bytes] = []
    cursor, n = 0, len(raw)
    unpack = _POSTING_HDR.unpack_from
    while cursor < n:
        _, _, title_tf, _, num_pos = unpack(raw, cursor)
        end = cursor + POSTING_HEADER_SIZE + num_pos * 2
        if title_tf:
            out.append(bytes(raw[cursor:end]))
        cursor = end
    return b"".join(out), len(out)


def _read_delta_file(path: Path) -> Dict[int, bytearray]:
    # Parses a delta log (records: word_id, byte_len, posting bytes) into {word_id: postings}.
    # Same format as InvertedIndex's inverted_delta.bin, so it can read either.
    postings: Dict[int, bytearray] = {}
    with open(path, "rb") as f:
        while True:
            hdr = f.read(DELTA_HEADER_SIZE)
            if len(hdr) < DELTA_HEADER_SIZE:
                break
            word_id, byte_len = struct.unpack(DELTA_HEADER_FORMAT, hdr)
            payload = f.read(byte_len)
            if len(payload) < byte_len:  # truncated tail from a crash: ignore
                break
            buf = postings.get(word_id)
            if buf is None:
                buf = postings[word_id] = bytearray()
            buf.extend(payload)
    return postings


def compute_boundaries(weights: Sequence[int], num_barrels: int) -> List[int]:
    """
    Splits word_ids 0..len(weights)-1 into contiguous ranges of ~equal total weight.
    Returns the start word_id of every barrel (first is always 0). Barrel b covers
    [boundaries[b], boundaries[b+1]). May return fewer barrels than requested when a
    single very heavy word swallows several quotas or the vocabulary is tiny.
    """
    n = len(weights)
    if n == 0:
        raise ValueError("cannot partition an empty vocabulary")
    num_barrels = max(1, min(num_barrels, n))
    total = sum(weights)
    boundaries = [0]
    acc = 0
    for word_id, w in enumerate(weights):
        acc += w
        k = len(boundaries)
        if k < num_barrels and word_id + 1 < n and acc * num_barrels >= total * k:
            boundaries.append(word_id + 1)
    return boundaries


# --------------------------------------------------------------------------- #
# One opened barrel (offset table in RAM + a file descriptor for pread)
# --------------------------------------------------------------------------- #
class _BarrelFile:
    __slots__ = ("data_path", "offsets_raw", "num_words", "fd")

    def __init__(self, data_path: Path, offsets_path: Path):
        with open(offsets_path, "rb") as f:
            self.offsets_raw = f.read()
        self.num_words = len(self.offsets_raw) // OFFSET_SIZE
        self.data_path = data_path
        self.fd: Optional[int] = None
        if hasattr(os, "pread"):
            self.fd = os.open(data_path, os.O_RDONLY)

    def entry(self, local: int) -> Tuple[int, int, int]:
        # (offset, byte_len, df) for the word at this local index; zeros if beyond the table.
        if local < 0 or local >= self.num_words:
            return 0, 0, 0
        return _OFFSET_ENTRY.unpack_from(self.offsets_raw, local * OFFSET_SIZE)

    def df(self, local: int) -> int:
        return self.entry(local)[2]

    def read(self, local: int) -> bytes:
        # Reads exactly one word's posting list: a single positioned read, no scanning.
        offset, byte_len, _ = self.entry(local)
        if byte_len == 0:
            return b""
        if self.fd is not None:
            chunks, got = [], 0
            while got < byte_len:
                part = os.pread(self.fd, byte_len - got, offset + got)
                if not part:
                    break
                chunks.append(part)
                got += len(part)
            return b"".join(chunks)
        with open(self.data_path, "rb") as f:  # Windows fallback (no os.pread)
            f.seek(offset)
            return f.read(byte_len)

    def __del__(self):
        fd = getattr(self, "fd", None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            self.fd = None


# --------------------------------------------------------------------------- #
# BarrelIndex
# --------------------------------------------------------------------------- #
class BarrelIndex:
    def __init__(self, index_dir: str = "index", max_cached_barrels: int = 8):
        self.index_dir = Path(index_dir)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self.barrel_dir = self.index_dir / "barrels"
        self.meta_path = self.barrel_dir / "barrels_meta.json"
        self.delta_path = self.barrel_dir / "barrels_delta.bin"

        self.max_cached_barrels = max(1, max_cached_barrels)
        self.num_barrels: int = 0
        self.vocab_size: int = 0
        self.has_short: bool = False
        self.boundaries: List[int] = []

        # LRU of opened barrels keyed by (kind, barrel_id). Only offset tables + fds are cached.
        self._cache: "OrderedDict[Tuple[str, int], _BarrelFile]" = OrderedDict()
        self._delta_postings: Dict[int, bytearray] = {}
        self._lock = threading.RLock()        # guards cache, meta fields, delta dict (held only briefly)
        self._merge_lock = threading.Lock()   # one build/merge at a time

        if self.meta_path.exists():
            self.load()

    # ----------------------------- paths ----------------------------------- #
    @staticmethod
    def _data_name(kind: str, b: int) -> str:
        return f"{kind}_barrel_{b:03d}.bin"

    @staticmethod
    def _off_name(kind: str, b: int) -> str:
        return f"{kind}_offsets_{b:03d}.bin"

    def _kinds(self) -> Tuple[str, ...]:
        return (KIND_FULL, KIND_SHORT) if self.has_short else (KIND_FULL,)

    # ----------------------------- loading --------------------------------- #
    def load(self) -> int:
        # Reads barrels_meta.json (tiny) and replays the delta log. Barrel files open lazily.
        with self._lock:
            with open(self.meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            if meta.get("version") != META_VERSION:
                raise ValueError(f"Unsupported barrels meta version: {meta.get('version')}")
            self.num_barrels = meta["num_barrels"]
            self.vocab_size = meta["vocab_size"]
            self.has_short = meta["has_short"]
            self.boundaries = list(meta["boundaries"])
            self._cache.clear()
            self._delta_postings = _read_delta_file(self.delta_path) if self.delta_path.exists() else {}
            return self.num_barrels

    def _get_handle(self, kind: str, b: int) -> _BarrelFile:
        # LRU lookup; caller must hold self._lock.
        key = (kind, b)
        handle = self._cache.get(key)
        if handle is not None:
            self._cache.move_to_end(key)
            return handle
        handle = _BarrelFile(self.barrel_dir / self._data_name(kind, b),
                             self.barrel_dir / self._off_name(kind, b))
        self._cache[key] = handle
        while len(self._cache) > self.max_cached_barrels:
            self._cache.popitem(last=False)  # fd closes once no reader still references it
        return handle

    def barrel_of(self, word_id: int) -> Optional[int]:
        # Which barrel holds this word? None if the word only exists in the delta log (new word).
        if word_id < 0 or word_id >= self.vocab_size or not self.boundaries:
            return None
        return bisect.bisect_right(self.boundaries, word_id) - 1

    # ----------------------------- building -------------------------------- #
    def build_from_inverted_index(self, inverted: InvertedIndex, num_barrels: int = 32,
                                  build_short: bool = True) -> Dict[str, Any]:
        """
        Divides inverted_index.bin into barrels. Streams the inverted index once, front to back,
        so RAM stays tiny. Any postings in inverted_delta.bin are folded in. Replaces any existing
        barrels (including the barrels delta log).
        """
        if num_barrels < 1:
            raise ValueError("num_barrels must be >= 1")
        if not (inverted.offsets_path.exists() and inverted.bin_path.exists()):
            raise FileNotFoundError("Build the inverted index first (src/inverted_index.py).")

        with self._merge_lock:
            t0 = time.perf_counter()
            with open(inverted.offsets_path, "rb") as f:
                entries = list(_OFFSET_ENTRY.iter_unpack(f.read()))
            inv_delta = _read_delta_file(inverted.delta_path) if inverted.delta_path.exists() else {}

            vocab_size = len(entries)
            if inv_delta:
                vocab_size = max(vocab_size, max(inv_delta) + 1)
            if vocab_size == 0:
                raise ValueError("inverted index is empty")

            # Size-balanced contiguous ranges. +OFFSET_SIZE so offset-table size is balanced too.
            weights = []
            for wid in range(vocab_size):
                byte_len = entries[wid][1] if wid < len(entries) else 0
                d = inv_delta.get(wid)
                weights.append(byte_len + (len(d) if d else 0) + OFFSET_SIZE)
            boundaries = compute_boundaries(weights, num_barrels)
            n = len(boundaries)

            new_dir = self.index_dir / "barrels.building"
            if new_dir.exists():
                shutil.rmtree(new_dir)
            new_dir.mkdir(parents=True)

            total_postings = 0
            with open(inverted.bin_path, "rb") as src:
                pos = 0
                for b in range(n):
                    lo = boundaries[b]
                    hi = boundaries[b + 1] if b + 1 < n else vocab_size
                    outs = {}
                    kinds = (KIND_FULL, KIND_SHORT) if build_short else (KIND_FULL,)
                    for kind in kinds:
                        outs[kind] = (open(new_dir / self._data_name(kind, b), "wb"),
                                      open(new_dir / self._off_name(kind, b), "wb"))
                    try:
                        for wid in range(lo, hi):
                            raw = b""
                            if wid < len(entries):
                                offset, byte_len, _ = entries[wid]
                                if byte_len:
                                    if offset != pos:
                                        src.seek(offset)
                                    raw = src.read(byte_len)
                                    pos = offset + byte_len
                            extra = inv_delta.get(wid)
                            if extra:
                                raw += bytes(extra)
                            df = _count_postings(raw) if raw else 0
                            total_postings += df
                            data_f, off_f = outs[KIND_FULL]
                            off_f.write(_OFFSET_ENTRY.pack(data_f.tell(), len(raw), df))
                            data_f.write(raw)
                            if build_short:
                                s_raw, s_df = _filter_short(raw) if raw else (b"", 0)
                                data_f, off_f = outs[KIND_SHORT]
                                off_f.write(_OFFSET_ENTRY.pack(data_f.tell(), len(s_raw), s_df))
                                data_f.write(s_raw)
                    finally:
                        for data_f, off_f in outs.values():
                            data_f.close()
                            off_f.close()

            meta = {
                "version": META_VERSION,
                "num_barrels": n,
                "vocab_size": vocab_size,
                "has_short": build_short,
                "boundaries": boundaries,
                "total_postings": total_postings,
                "strategy": "size-balanced contiguous word_id ranges",
            }
            self._write_meta(new_dir / "barrels_meta.json", meta)

            with self._lock:  # swap in the new barrel set
                self._cache.clear()
                if self.barrel_dir.exists():
                    shutil.rmtree(self.barrel_dir)
                os.replace(new_dir, self.barrel_dir)
                self.load()

            return {"num_barrels": n, "vocab_size": vocab_size, "total_postings": total_postings,
                    "has_short": build_short, "seconds": time.perf_counter() - t0}

    @staticmethod
    def _write_meta(path: Path, meta: Dict[str, Any]) -> None:
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f)
        os.replace(tmp, path)

    # ----------------------------- reading --------------------------------- #
    def _snapshot(self, word_id: int, short_only: bool):
        # Takes a consistent (barrel handle, local index, delta bytes) view under the lock.
        # Disk reads then happen outside the lock, so searches never queue behind each other.
        if short_only and not self.has_short:
            raise ValueError("Barrels were built without short barrels (build_short=False).")
        with self._lock:
            handle, local = None, 0
            b = self.barrel_of(word_id)
            if b is not None:
                handle = self._get_handle(KIND_SHORT if short_only else KIND_FULL, b)
                local = word_id - self.boundaries[b]
            d = self._delta_postings.get(word_id)
            delta_raw = bytes(d) if d else b""
        if short_only and delta_raw:
            delta_raw = _filter_short(delta_raw)[0]
        return handle, local, delta_raw

    def get_doc_freq(self, word_id: int, short_only: bool = False) -> int:
        handle, local, delta_raw = self._snapshot(word_id, short_only)
        base = handle.df(local) if handle is not None else 0
        return base + (_count_postings(delta_raw) if delta_raw else 0)

    def get_postings(self, word_id: int, include_positions: bool = True,
                     short_only: bool = False) -> List[Dict[str, Any]]:
        # Same output as InvertedIndex.get_postings, read from one barrel with one pread.
        handle, local, delta_raw = self._snapshot(word_id, short_only)
        postings: List[Dict[str, Any]] = []
        if handle is not None:
            raw = handle.read(local)
            if raw:
                postings = InvertedIndex._unpack_postings_buffer(raw, include_positions=include_positions)
        if delta_raw:
            postings.extend(InvertedIndex._unpack_postings_buffer(delta_raw, include_positions=include_positions))
        return postings

    def get_posting_tuples(self, word_id: int, short_only: bool = False) -> List[Tuple[int, int, int, int]]:
        # Fast path for scoring: (doc_id, tf, title_tf, author_tf), sorted by doc_id.
        handle, local, delta_raw = self._snapshot(word_id, short_only)
        tuples: List[Tuple[int, int, int, int]] = []
        if handle is not None:
            raw = handle.read(local)
            if raw:
                tuples = InvertedIndex._unpack_posting_tuples_buffer(raw)
        if delta_raw:
            tuples.extend(InvertedIndex._unpack_posting_tuples_buffer(delta_raw))
        return tuples

    def _intersect(self, word_ids: Iterable[int], short_only: bool) -> List[int]:
        lists = []
        for wid in set(word_ids):
            doc_ids = [t[0] for t in self.get_posting_tuples(wid, short_only=short_only)]
            if not doc_ids:
                return []
            lists.append(doc_ids)
        if not lists:
            return []
        lists.sort(key=len)  # start from the rarest word
        result = set(lists[0])
        for other in lists[1:]:
            result.intersection_update(other)
            if not result:
                break
        return sorted(result)

    def find_matching_docs(self, word_ids: Sequence[int], short_first: bool = True,
                           min_results: int = 100) -> Tuple[List[int], str]:
        """
        Documents containing ALL the given words (words need not be adjacent).
        Mirrors Fig. 4 of the paper: look in the short (title) barrels first; only if they give fewer
        than min_results documents, fall back to the full barrels. Returns (doc_ids, "short"|"full").
        """
        if short_first and self.has_short:
            docs = self._intersect(word_ids, short_only=True)
            if len(docs) >= min_results:
                return docs, KIND_SHORT
        return self._intersect(word_ids, short_only=False), KIND_FULL

    # ----------------------------- dynamic adds ---------------------------- #
    def add_document(self, doc_id: int, forward_terms) -> int:
        return self.add_documents([(doc_id, forward_terms)])

    def add_documents(self, docs_forward_terms) -> int:
        """
        Indexes new documents (same input as InvertedIndex.add_documents / ForwardIndex.add_documents
        with return_terms=True). Append-only delta log + RAM dict; visible to searches immediately.
        Cost is O(unique words in the new docs), not dependent on index size.
        """
        if not docs_forward_terms:
            return 0
        packed: List[Tuple[int, bytes]] = []
        chunks: List[bytes] = []
        for doc_id, forward_terms in docs_forward_terms:
            for word_id, tf, title_tf, author_tf, pos_data in forward_terms:
                pb = InvertedIndex._pack_posting(doc_id, tf, title_tf, author_tf, pos_data)
                packed.append((word_id, pb))
                chunks.append(struct.pack(DELTA_HEADER_FORMAT, word_id, len(pb)))
                chunks.append(pb)
        with self._lock:
            self.barrel_dir.mkdir(parents=True, exist_ok=True)
            with open(self.delta_path, "ab") as f:
                f.write(b"".join(chunks))
            for word_id, pb in packed:
                buf = self._delta_postings.get(word_id)
                if buf is None:
                    buf = self._delta_postings[word_id] = bytearray()
                buf.extend(pb)
        return len(packed)

    def delta_posting_count(self) -> int:
        with self._lock:
            return sum(_count_postings(b) for b in self._delta_postings.values())

    def merge_delta(self) -> Dict[str, Any]:
        """
        Folds the delta log into the barrels. Only barrels that actually received new postings are
        rewritten (new words extend the last barrel). Heavy work happens OUTSIDE the lock into .tmp
        files; the swap itself is a few os.replace calls under the lock, and readers that already hold
        an old barrel handle keep reading a consistent old view. Documents added during the merge stay
        in the delta log for the next merge.
        """
        with self._merge_lock:
            t0 = time.perf_counter()
            with self._lock:
                if not self._delta_postings:
                    return {"barrels_rewritten": 0, "postings_merged": 0, "seconds": 0.0}
                snapshot = {w: bytes(buf) for w, buf in self._delta_postings.items()}
                old_vocab = self.vocab_size
                boundaries = list(self.boundaries)
                n = self.num_barrels
                kinds = self._kinds()

            new_vocab = max(old_vocab, max(snapshot) + 1)
            by_barrel: Dict[int, Dict[int, bytes]] = {}
            for wid, raw in snapshot.items():
                b = bisect.bisect_right(boundaries, wid) - 1  # new words fall into the last barrel
                by_barrel.setdefault(b, {})[wid] = raw

            pending: List[Tuple[Path, Path]] = []
            merged_postings = 0
            for b, words in by_barrel.items():
                lo = boundaries[b]
                hi = boundaries[b + 1] if b + 1 < n else new_vocab
                for kind in kinds:
                    with self._lock:
                        old = self._get_handle(kind, b)
                    data_final = self.barrel_dir / self._data_name(kind, b)
                    off_final = self.barrel_dir / self._off_name(kind, b)
                    data_tmp = data_final.with_name(data_final.name + ".tmp")
                    off_tmp = off_final.with_name(off_final.name + ".tmp")
                    with open(data_tmp, "wb") as data_f, open(off_tmp, "wb") as off_f:
                        for wid in range(lo, hi):
                            local = wid - lo
                            raw = old.read(local) if local < old.num_words else b""
                            df = old.df(local)
                            extra = words.get(wid)
                            if extra:
                                if kind == KIND_SHORT:
                                    extra = _filter_short(extra)[0]
                                if extra:
                                    raw += extra
                                    df += _count_postings(extra)
                            off_f.write(_OFFSET_ENTRY.pack(data_f.tell(), len(raw), df))
                            data_f.write(raw)
                    pending.append((data_tmp, data_final))
                    pending.append((off_tmp, off_final))
                merged_postings += sum(_count_postings(r) for r in words.values())

            with self._lock:  # atomic-for-readers commit
                for tmp, final in pending:
                    os.replace(tmp, final)
                for b in by_barrel:
                    for kind in kinds:
                        self._cache.pop((kind, b), None)
                self.vocab_size = new_vocab
                meta_path = self.meta_path
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                meta["vocab_size"] = new_vocab
                meta["total_postings"] = meta.get("total_postings", 0) + merged_postings
                self._write_meta(meta_path, meta)

                # Drop exactly what was merged; keep anything appended while we were merging.
                for wid, raw in snapshot.items():
                    buf = self._delta_postings.get(wid)
                    if buf is not None:
                        del buf[:len(raw)]
                        if not buf:
                            del self._delta_postings[wid]
                if self._delta_postings:
                    tmp = self.delta_path.with_name(self.delta_path.name + ".tmp")
                    with open(tmp, "wb") as f:
                        for wid, buf in self._delta_postings.items():
                            f.write(struct.pack(DELTA_HEADER_FORMAT, wid, len(buf)))
                            f.write(bytes(buf))
                    os.replace(tmp, self.delta_path)
                elif self.delta_path.exists():
                    self.delta_path.unlink()

            return {"barrels_rewritten": len(by_barrel), "postings_merged": merged_postings,
                    "new_vocab_size": new_vocab, "seconds": time.perf_counter() - t0}

    # ----------------------------- reporting ------------------------------- #
    def describe(self) -> List[Dict[str, Any]]:
        # Per-barrel summary (word range, words, postings, bytes), read straight from disk.
        rows = []
        for b in range(self.num_barrels):
            lo = self.boundaries[b]
            hi = self.boundaries[b + 1] if b + 1 < self.num_barrels else self.vocab_size
            row = {"barrel": b, "word_id_range": (lo, hi - 1), "words": hi - lo}
            for kind in self._kinds():
                with open(self.barrel_dir / self._off_name(kind, b), "rb") as f:
                    row[f"{kind}_postings"] = sum(e[2] for e in _OFFSET_ENTRY.iter_unpack(f.read()))
                row[f"{kind}_bytes"] = os.path.getsize(self.barrel_dir / self._data_name(kind, b))
            rows.append(row)
        return rows

    def cached_barrels(self) -> List[Tuple[str, int]]:
        with self._lock:
            return list(self._cache.keys())

    def close(self) -> None:
        with self._lock:
            self._cache.clear()


if __name__ == "__main__":
    try:
        from src.lexicon import Lexicon
    except ImportError:
        from lexicon import Lexicon

    project_root = Path(__file__).resolve().parent.parent
    index_dir = project_root / "index"

    lex = Lexicon(index_dir=str(index_dir))
    vocab = lex.load()
    inv = InvertedIndex(index_dir=str(index_dir))
    print(f"Lexicon: {vocab:,} words | inverted index: {inv.num_words:,} words")

    barrels = BarrelIndex(index_dir=str(index_dir))
    stats = barrels.build_from_inverted_index(inv, num_barrels=32, build_short=True)
    print(f"Built {stats['num_barrels']} barrels over {stats['vocab_size']:,} words, "
          f"{stats['total_postings']:,} postings in {stats['seconds']:.2f}s")

    print(f"\n{'barrel':>6} {'word_id range':>20} {'words':>8} {'full postings':>14} {'full MB':>8} {'short postings':>15} {'short MB':>9}")
    for r in barrels.describe():
        lo, hi = r["word_id_range"]
        print(f"{r['barrel']:>6} {f'{lo}-{hi}':>20} {r['words']:>8} {r['full_postings']:>14,} "
              f"{r['full_bytes'] / 1048576:>8.2f} {r['short_postings']:>15,} {r['short_bytes'] / 1048576:>9.2f}")

    # Correctness: barrels must return exactly what the monolithic inverted index returns.
    t0 = time.perf_counter()
    mismatches = sum(1 for wid in range(vocab)
                     if barrels.get_posting_tuples(wid) != inv.get_posting_tuples(wid))
    print(f"\nVerified {vocab:,} words against inverted_index.bin: {mismatches} mismatches "
          f"({time.perf_counter() - t0:.1f}s)")

    # Query timing on the most frequent words (worst case for posting-list size).
    top = sorted(range(vocab), key=lambda w: lex.df[w], reverse=True)
    for k in (1, 2, 3, 4, 5):
        ids = top[:k]
        t0 = time.perf_counter()
        docs, src = barrels.find_matching_docs(ids, short_first=False)
        ms = (time.perf_counter() - t0) * 1000
        words = [lex.id_to_word[i] for i in ids]
        print(f"  {k}-word AND (full barrels) {words}: {len(docs):,} docs in {ms:.1f} ms")
    print(f"Barrels resident in RAM: {len(barrels.cached_barrels())} of {barrels.num_barrels * 2}")
    inv.close()
