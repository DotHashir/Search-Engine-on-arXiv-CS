import os
import struct
import threading
import time
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple, Union

try:
    from src.forward_index import ForwardIndex
    from src.lexicon import Lexicon
except ImportError:
    from forward_index import ForwardIndex
    from lexicon import Lexicon


# Offset table entry: offset (uint64, 8B) + byte_length (uint32, 4B) + doc_freq (uint32, 4B) = 16 bytes
OFFSET_FORMAT = "<QII"
OFFSET_SIZE = struct.calcsize(OFFSET_FORMAT)

# Posting header: doc_id (uint32, 4B) + tf (uint16, 2B) + title_tf (uint8, 1B) + author_tf (uint8, 1B) + num_pos (uint16, 2B) = 10 bytes
POSTING_HEADER_FORMAT = "<IHBBH"
POSTING_HEADER_SIZE = struct.calcsize(POSTING_HEADER_FORMAT)

# Delta log record header: word_id (uint32, 4B) + posting_byte_len (uint32, 4B) = 8 bytes
DELTA_HEADER_FORMAT = "<II"
DELTA_HEADER_SIZE = struct.calcsize(DELTA_HEADER_FORMAT)

class InvertedIndex:
    def __init__(self, index_dir: str = "index"):
        self.index_dir = Path(index_dir)
        self.index_dir.mkdir(parents=True, exist_ok=True)

        self.bin_path = self.index_dir / "inverted_index.bin"
        self.offsets_path = self.index_dir / "inverted_offsets.bin"
        self.delta_path = self.index_dir / "inverted_delta.bin"

        self.num_words: int = 0
        self._offsets_raw: bytes = b""
        self._bin_fd: Optional[int] = None
        self._delta_postings: Dict[int, bytearray] = {}
        self._delta_df: Dict[int, int] = {}
        self._lock = threading.RLock()

        if self.offsets_path.exists():
            self._load_offsets()
        if self.delta_path.exists():
            self._load_delta()

    def _load_offsets(self) -> None:
        # Caches the compact fixed-width offset table (~1.6 MB for 100k words) in RAM for 0-seek df & 1-seek postings.
        with open(self.offsets_path, "rb") as f:
            self._offsets_raw = f.read()
        self.num_words = len(self._offsets_raw) // OFFSET_SIZE

    def _read_bin_slice(self, offset: int, byte_len: int) -> bytes:
        # Thread-safely reads a contiguous slice from inverted_index.bin without reopening the file per term.
        if hasattr(os, "pread"):
            fd = self._bin_fd
            if fd is None:
                with self._lock:
                    if self._bin_fd is None:
                        self._bin_fd = os.open(self.bin_path, os.O_RDONLY)
                    fd = self._bin_fd
            return os.pread(fd, byte_len, offset)

        with open(self.bin_path, "rb") as bin_f:
            bin_f.seek(offset)
            return bin_f.read(byte_len)

    def close(self) -> None:
        with self._lock:
            if self._bin_fd is not None:
                os.close(self._bin_fd)
                self._bin_fd = None

    def _load_delta(self) -> None:
        # Reloads any dynamic added postings persisted in inverted_delta.bin
        self._delta_postings.clear()
        self._delta_df.clear()

        with open(self.delta_path, "rb") as f:
            while True:
                hdr = f.read(DELTA_HEADER_SIZE)
                if len(hdr) < DELTA_HEADER_SIZE:
                    break
                word_id, byte_len = struct.unpack(DELTA_HEADER_FORMAT, hdr)
                posting_bytes = f.read(byte_len)
                if len(posting_bytes) < byte_len:
                    break

                buf = self._delta_postings.get(word_id)
                if buf is None:
                    buf = bytearray()
                    self._delta_postings[word_id] = buf
                buf.extend(posting_bytes)
                self._delta_df[word_id] = self._delta_df.get(word_id, 0) + 1

    @staticmethod
    def _pack_posting(doc_id: int, tf: int, title_tf: int, author_tf: int, positions_or_bytes: Union[List[int], bytes, bytearray]) -> bytes:
        # Packs a single document posting into raw binary bytes.
        if isinstance(positions_or_bytes, (bytes, bytearray)):
            num_pos = min(65535, len(positions_or_bytes) // 2)
            pos_bytes = bytes(positions_or_bytes[:num_pos * 2])
        else:
            num_pos = min(65535, len(positions_or_bytes))
            pos_bytes = (struct.pack(f"<{num_pos}H", *positions_or_bytes[:num_pos]) if num_pos > 0 else b"")

        header = struct.pack(POSTING_HEADER_FORMAT, doc_id, min(65535, tf), min(255, title_tf), min(255, author_tf), num_pos)
        return header + pos_bytes

    @staticmethod
    def _unpack_postings_buffer(raw: Union[bytes, bytearray], include_positions: bool = True) -> List[Dict[str, Any]]:
        # Unpacks a contiguous byte buffer of postings into python dicts.
        postings: List[Dict[str, Any]] = []
        cursor = 0
        total_len = len(raw)

        while cursor < total_len:
            doc_id, tf, title_tf, author_tf, num_pos = struct.unpack_from(POSTING_HEADER_FORMAT, raw, cursor)
            cursor += POSTING_HEADER_SIZE
            pos_byte_len = num_pos * 2

            if include_positions:
                positions = list(struct.unpack_from(f"<{num_pos}H", raw, cursor)) if num_pos > 0 else []
            else:
                positions = []

            cursor += pos_byte_len
            abstract_tf = max(0, tf - title_tf - author_tf)

            postings.append({
                "doc_id": doc_id,
                "tf": tf,
                "title_tf": title_tf,
                "abstract_tf": abstract_tf,
                "author_tf": author_tf,
                "in_title": title_tf > 0,
                "in_abstract": abstract_tf > 0,
                "in_authors": author_tf > 0,
                "positions": positions
            })

        return postings

    @staticmethod
    def _unpack_posting_tuples_buffer(raw: Union[bytes, bytearray]) -> List[Tuple[int, int, int, int]]:
        # Fast-path unpacker returning (doc_id, tf, title_tf, author_tf) tuples without dict or position allocations.
        tuples: List[Tuple[int, int, int, int]] = []
        cursor = 0
        total_len = len(raw)

        while cursor < total_len:
            doc_id, tf, title_tf, author_tf, num_pos = struct.unpack_from(POSTING_HEADER_FORMAT, raw, cursor)
            cursor += POSTING_HEADER_SIZE + num_pos * 2
            tuples.append((doc_id, tf, title_tf, author_tf))

        return tuples

    def build_from_forward_index(self, forward_index: ForwardIndex, vocab_size: int, num_passes: int = 1) -> Tuple[int, int]:
        """
        Builds inverted_index.bin + inverted_offsets.bin from ForwardIndex.

        Uses compact per-word bytearrays so 75,000 papers fit ~200 MB RAM with num_passes=1.
        Increasing num_passes divides peak RAM proportionally by processing word_id ranges in chunks.

        Returns (num_words, total_postings).
        """
        if vocab_size <= 0:
            raise ValueError("vocab_size must be positive")
        if num_passes < 1:
            raise ValueError("num_passes must be >= 1")

        with self._lock:
            tmp_bin = self.bin_path.with_suffix(".bin.tmp")
            tmp_off = self.offsets_path.with_suffix(".bin.tmp")
            total_postings = 0
            chunk_size = (vocab_size + num_passes - 1) // num_passes

            with open(tmp_bin, "wb") as bin_f, \
                 open(tmp_off, "wb") as off_f:
                for pass_idx in range(num_passes):
                    lo = pass_idx * chunk_size
                    hi = min(vocab_size, lo + chunk_size)
                    if lo >= hi:
                        break

                    span = hi - lo
                    buffers = [bytearray() for _ in range(span)]
                    df_counts = [0] * span

                    for doc_id, terms in forward_index.iter_documents(unpack_positions=False):
                        for word_id, tf, title_tf, author_tf, pos_bytes in terms:
                            if lo <= word_id < hi:
                                idx = word_id - lo
                                num_pos = len(pos_bytes) // 2
                                buffers[idx].extend(
                                    struct.pack(POSTING_HEADER_FORMAT, doc_id, tf, title_tf, author_tf, num_pos)
                                )
                                if pos_bytes:
                                    buffers[idx].extend(pos_bytes)
                                df_counts[idx] += 1
                                total_postings += 1

                    for idx in range(span):
                        buf = buffers[idx]
                        offset = bin_f.tell()
                        if buf:
                            bin_f.write(buf)
                        off_f.write(struct.pack(OFFSET_FORMAT, offset, len(buf), df_counts[idx]))

                    # Releases this chunk's buffers before starting the next pass
                    del buffers
                    del df_counts

            self.close()
            os.replace(tmp_bin, self.bin_path)
            os.replace(tmp_off, self.offsets_path)

            # Clears any stale delta log after a full rebuild
            if self.delta_path.exists():
                self.delta_path.unlink()
            self._delta_postings.clear()
            self._delta_df.clear()
            self._load_offsets()

            return self.num_words, total_postings

    def add_document(self, doc_id: int, forward_terms: List[Tuple[int, int, int, int, Union[List[int], bytes, bytearray]]]) -> int:
        """
        Dynamically indexes a newly added document into the inverted index via the append-only delta log in O(unique_words_in_doc) time.

        forward_terms: list of (word_id, tf, title_tf, author_tf, positions_or_bytes)
        """
        return self.add_documents([(doc_id, forward_terms)])

    def add_documents(self, docs_forward_terms: List[Tuple[int, List[Tuple[int, int, int, int, Union[List[int], bytes, bytearray]]]]]) -> int:
        # Dynamically indexes a batch of newly added documents in a single delta log append without blocking search reads.
        if not docs_forward_terms:
            return 0

        with self._lock:
            delta_chunks: List[bytes] = []
            packed_entries: List[Tuple[int, bytes]] = []

            for doc_id, forward_terms in docs_forward_terms:
                for word_id, tf, title_tf, author_tf, pos_data in forward_terms:
                    posting_bytes = self._pack_posting(doc_id, tf, title_tf, author_tf, pos_data)
                    packed_entries.append((word_id, posting_bytes))
                    delta_chunks.append(struct.pack(DELTA_HEADER_FORMAT, word_id, len(posting_bytes)))
                    delta_chunks.append(posting_bytes)

            if delta_chunks:
                with open(self.delta_path, "ab") as f:
                    f.write(b"".join(delta_chunks))

                for word_id, posting_bytes in packed_entries:
                    buf = self._delta_postings.get(word_id)
                    if buf is None:
                        buf = bytearray()
                        self._delta_postings[word_id] = buf
                    buf.extend(posting_bytes)
                    self._delta_df[word_id] = self._delta_df.get(word_id, 0) + 1

        return len(packed_entries)

    def get_doc_freq(self, word_id: int) -> int:
        # Returns document frequency for word_id in O(1) from RAM without disk seeks.
        offsets_raw = self._offsets_raw
        num_words = len(offsets_raw) // OFFSET_SIZE
        base_df = 0
        if 0 <= word_id < num_words:
            _, _, base_df = struct.unpack_from(OFFSET_FORMAT, offsets_raw, word_id * OFFSET_SIZE)
        with self._lock:
            delta_df = self._delta_df.get(word_id, 0)
        return base_df + delta_df

    def get_postings(self, word_id: int, include_positions: bool = True) -> List[Dict[str, Any]]:
        # Fetches the full doc_id-sorted posting list for word_id in 1 disk read plus any thread-safely snapshotted delta postings.
        postings: List[Dict[str, Any]] = []
        offsets_raw = self._offsets_raw
        num_words = len(offsets_raw) // OFFSET_SIZE

        if 0 <= word_id < num_words:
            offset, byte_len, _ = struct.unpack_from(
                OFFSET_FORMAT, offsets_raw, word_id * OFFSET_SIZE
            )
            if byte_len > 0:
                raw = self._read_bin_slice(offset, byte_len)
                postings = self._unpack_postings_buffer(
                    raw, include_positions=include_positions
                )

        with self._lock:
            delta_buf = self._delta_postings.get(word_id)
            delta_raw = bytes(delta_buf) if delta_buf else b""

        if delta_raw:
            postings.extend(
                self._unpack_postings_buffer(
                    delta_raw, include_positions=include_positions
                )
            )

        return postings

    def get_posting_tuples(self, word_id: int) -> List[Tuple[int, int, int, int]]:
        # Lightweight query scoring path returning (doc_id, tf, title_tf, author_tf) tuples in 1 disk read.
        tuples: List[Tuple[int, int, int, int]] = []
        offsets_raw = self._offsets_raw
        num_words = len(offsets_raw) // OFFSET_SIZE

        if 0 <= word_id < num_words:
            offset, byte_len, _ = struct.unpack_from(
                OFFSET_FORMAT, offsets_raw, word_id * OFFSET_SIZE
            )
            if byte_len > 0:
                raw = self._read_bin_slice(offset, byte_len)
                tuples = self._unpack_posting_tuples_buffer(raw)

        with self._lock:
            delta_buf = self._delta_postings.get(word_id)
            delta_raw = bytes(delta_buf) if delta_buf else b""

        if delta_raw:
            tuples.extend(self._unpack_posting_tuples_buffer(delta_raw))

        return tuples

if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    index_dir = project_root / "index"

    lex = Lexicon(index_dir=str(index_dir))
    vocab_size = lex.load()
    print(f"Loaded lexicon: {vocab_size:,} words.")

    fwd = ForwardIndex(index_dir=str(index_dir))
    print(f"Forward index documents: {fwd.num_docs:,}")

    inv = InvertedIndex(index_dir=str(index_dir))
    t0 = time.perf_counter()
    num_words, total_postings = inv.build_from_forward_index(
        fwd, vocab_size=vocab_size, num_passes=1
    )
    elapsed = time.perf_counter() - t0

    bin_mb = inv.bin_path.stat().st_size / (1024 * 1024)
    off_mb = inv.offsets_path.stat().st_size / (1024 * 1024)
    print(
        f"Built inverted index in {elapsed:.2f}s: "
        f"{num_words:,} words, {total_postings:,} postings "
        f"({bin_mb:.2f} MB data + {off_mb:.2f} MB offsets)."
    )

    # Sanity check against lexicon df and doc_id ordering
    for sample_word in ("graph", "neural", "algorithms", "the"):
        wid = lex.get_word_id(sample_word)
        if wid is not None:
            lex_df, lex_cf = lex.get_stats(wid)
            postings = inv.get_postings(wid)
            is_sorted = all(
                postings[i]["doc_id"] < postings[i + 1]["doc_id"]
                for i in range(len(postings) - 1)
            )
            print(
                f"  '{sample_word}' (word_id={wid}): "
                f"lex_df={lex_df}, inv_df={len(postings)}, sorted={is_sorted}, "
                f"first_hit={postings[0] if postings else None}"
            )
    inv.close()
