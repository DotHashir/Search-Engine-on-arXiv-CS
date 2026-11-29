import json
import os
import struct
import threading
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

try:
    from src.lexicon import Lexicon
    from src.tokenizer import tokenize_document, Token
except ImportError:
    from lexicon import Lexicon
    from tokenizer import tokenize_document, Token

# Offset table entry: offset (uint64, 8B) + byte_length (uint32, 4B) = 12 bytes
OFFSET_FORMAT = "<QI"
OFFSET_SIZE = struct.calcsize(OFFSET_FORMAT)

# Document record header: doc_id (uint32, 4B) + num_unique_words (uint16, 2B) + doc_len (uint16, 2B) = 8 bytes
DOC_HEADER_FORMAT = "<IHH"
DOC_HEADER_SIZE = struct.calcsize(DOC_HEADER_FORMAT)

# Per-term hit header: word_id (uint32, 4B) + tf (uint16, 2B) + title_tf (uint8, 1B) + author_tf (uint8, 1B) + num_pos (uint16, 2B) = 10 bytes
TERM_HEADER_FORMAT = "<IHBBH"
TERM_HEADER_SIZE = struct.calcsize(TERM_HEADER_FORMAT)

class ForwardIndex:
    def __init__(self, index_dir: str = "index"):
        self.index_dir = Path(index_dir)
        self.index_dir.mkdir(parents=True, exist_ok=True)

        self.bin_path = self.index_dir / "forward_index.bin"
        self.offset_path = self.index_dir / "forward_offsets.bin"
        self.num_docs: int = 0
        self._lock = threading.RLock()

        if self.bin_path.exists() and self.offset_path.exists():
            self.num_docs = os.path.getsize(self.offset_path) // OFFSET_SIZE

    @staticmethod
    def _pack_document(doc_id: int, tokens: List[Token], lexicon: Lexicon, strict: bool = True) -> Tuple[bytes, List[Tuple[int, int, int, int, bytes]]]:
        # Groups a document's tokens by word_id and returns (packed_doc_bytes, forward_terms_for_inverted_index).
        grouped: Dict[int, Dict[str, Any]] = {}
        valid_token_count = 0

        for tok in tokens:
            word_id = lexicon.get_word_id(tok.word)
            if word_id is None:
                if strict:
                    raise KeyError(f"Word {tok.word!r} not found in lexicon; update lexicon before encoding.")
                continue

            valid_token_count += 1
            entry = grouped.get(word_id)
            if entry is None:
                entry = {"abstract_tf": 0, "title_tf": 0, "author_tf": 0, "positions": []}
                grouped[word_id] = entry

            # Accumulate per-field term frequencies from token attributes
            field = getattr(tok, "field")
            if field == "title":
                entry["title_tf"] = min(255, entry["title_tf"] + 1)
            elif field == "authors":
                entry["author_tf"] = min(255, entry["author_tf"] + 1)
            else:
                entry["abstract_tf"] = min(65535, entry["abstract_tf"] + 1)

            if tok.position <= 65535 and len(entry["positions"]) < 65535:
                entry["positions"].append(tok.position)

        sorted_word_ids = sorted(grouped.keys())
        num_terms = min(65535, len(sorted_word_ids))
        sorted_word_ids = sorted_word_ids[:num_terms]
        doc_len = min(65535, valid_token_count)

        chunks = [struct.pack(DOC_HEADER_FORMAT, doc_id, num_terms, doc_len)]
        forward_terms: List[Tuple[int, int, int, int, bytes]] = []
        for word_id in sorted_word_ids:
            entry = grouped[word_id]
            positions = entry["positions"]
            num_pos = len(positions)
            tf = min(65535, entry["title_tf"] + entry["author_tf"] + entry["abstract_tf"])
            chunks.append(struct.pack(TERM_HEADER_FORMAT, word_id, tf, entry["title_tf"], entry["author_tf"], num_pos))
            pos_bytes = struct.pack(f"<{num_pos}H", *positions) if num_pos > 0 else b"" # The * unpacks the positions so that each element is passed as a separate argument
            if pos_bytes:
                chunks.append(pos_bytes)
            forward_terms.append((word_id, tf, entry["title_tf"], entry["author_tf"], pos_bytes))

        return b"".join(chunks), forward_terms # Converts chunks into a bytes object without any separation

    @staticmethod
    def _encode_tokens(doc_id: int, tokens: List[Token], lexicon: Lexicon, strict: bool = True) -> bytes:
        # Groups a document's tokens by word_id and packs them into binary bytes.
        packed, _ = ForwardIndex._pack_document(doc_id, tokens, lexicon, strict=strict)
        return packed

    def build_from_doc_info(self, doc_info_path: str, lexicon: Lexicon, include_authors: bool = True) -> int:
        # Streams index/doc_info.jsonl and builds forward_index.bin + forward_offsets.bin
        with self._lock:
            doc_count = 0
            tmp_bin = self.bin_path.with_suffix(".bin.tmp")
            tmp_off = self.offset_path.with_suffix(".bin.tmp")

            with open(doc_info_path, "r", encoding="utf-8") as src_f, \
                 open(tmp_bin, "wb") as bin_f, \
                 open(tmp_off, "wb") as off_f:

                for line in src_f:
                    line = line.strip()
                    if not line:
                        continue
                    doc = json.loads(line)
                    doc_id = doc["doc_id"]
                    if doc_id != doc_count:
                        raise ValueError(f"Expected sequential doc_id {doc_count}, got {doc_id}")

                    authors = doc.get("authors", "") if include_authors else ""
                    tokens = tokenize_document(doc.get("title", ""), doc.get("abstract", ""), authors)
                    packed = self._encode_tokens(doc_id, tokens, lexicon)
                    offset = bin_f.tell()
                    bin_f.write(packed)
                    off_f.write(struct.pack(OFFSET_FORMAT, offset, len(packed)))
                    doc_count += 1

            os.replace(tmp_bin, self.bin_path)
            os.replace(tmp_off, self.offset_path)
            self.num_docs = doc_count
            return self.num_docs

    def add_document(self, doc_id: int, tokens: List[Token], lexicon: Lexicon) -> List[Tuple[int, int, int, int, bytes]]:
        # Appends a single newly indexed document in O(1) without blocking readers, returning grouped terms for InvertedIndex.
        with self._lock:
            if doc_id != self.num_docs:
                raise ValueError(f"Expected next sequential doc_id {self.num_docs}, got {doc_id}")

            packed, forward_terms = self._pack_document(doc_id, tokens, lexicon)
            with open(self.bin_path, "ab") as bin_f, \
                 open(self.offset_path, "ab") as off_f:
                bin_f.seek(0, os.SEEK_END)
                offset = bin_f.tell()
                bin_f.write(packed)
                off_f.write(struct.pack(OFFSET_FORMAT, offset, len(packed)))

            self.num_docs += 1
            return forward_terms

    def add_documents(self, docs_tokens: List[Tuple[int, List[Token]]], lexicon: Lexicon, return_terms: bool = False):
        # Appends a batch of newly indexed documents in a single file open without blocking readers.
        if not docs_tokens:
            return [] if return_terms else 0

        with self._lock:
            expected_id = self.num_docs
            encoded_batch: List[bytes] = []
            docs_forward_terms: List[Tuple[int, List[Tuple[int, int, int, int, bytes]]]] = []
            for doc_id, tokens in docs_tokens:
                if doc_id != expected_id:
                    raise ValueError(f"Expected next sequential doc_id {expected_id}, got {doc_id}")
                packed, forward_terms = self._pack_document(doc_id, tokens, lexicon)
                encoded_batch.append(packed)
                if return_terms:
                    docs_forward_terms.append((doc_id, forward_terms))
                expected_id += 1

            with open(self.bin_path, "ab") as bin_f, \
                 open(self.offset_path, "ab") as off_f:
                bin_f.seek(0, os.SEEK_END)
                offset = bin_f.tell()
                for packed in encoded_batch:
                    bin_f.write(packed)
                    off_f.write(struct.pack(OFFSET_FORMAT, offset, len(packed)))
                    offset += len(packed)

            self.num_docs = expected_id
            return docs_forward_terms if return_terms else len(encoded_batch)

    def get_document_hits(self, doc_id: int) -> Dict[str, Any]:
        # Unpacks the forward index entry for a single doc_id in O(1) disk seeks.
        if doc_id < 0 or doc_id >= self.num_docs:
            raise IndexError(f"doc_id {doc_id} out of range (0..{self.num_docs - 1})")

        with open(self.offset_path, "rb") as off_f:
            off_f.seek(doc_id * OFFSET_SIZE)
            offset, byte_len = struct.unpack(OFFSET_FORMAT, off_f.read(OFFSET_SIZE))

        with open(self.bin_path, "rb") as bin_f:
            bin_f.seek(offset)
            raw = bin_f.read(byte_len)

        stored_doc_id, num_terms, doc_len = struct.unpack_from(DOC_HEADER_FORMAT, raw, 0)
        cursor = DOC_HEADER_SIZE
        terms: List[Dict[str, Any]] = []

        for _ in range(num_terms):
            word_id, tf, title_tf, author_tf, num_pos = struct.unpack_from(TERM_HEADER_FORMAT, raw, cursor)
            cursor += TERM_HEADER_SIZE
            positions = list(struct.unpack_from(f"<{num_pos}H", raw, cursor)) if num_pos > 0 else []
            cursor += num_pos * 2
            abstract_tf = max(0, tf - title_tf - author_tf)

            terms.append({
                "word_id": word_id,
                "tf": tf,
                "title_tf": title_tf,
                "abstract_tf": abstract_tf,
                "author_tf": author_tf,
                "in_title": title_tf > 0,
                "in_abstract": abstract_tf > 0,
                "in_authors": author_tf > 0,
                "positions": positions
            })

        return {"doc_id": stored_doc_id, "doc_len": doc_len, "terms": terms}

    def iter_documents(self, unpack_positions: bool = True):
        # Streams all documents sequentially from disk (used by InvertedIndex builder).
        if not (self.bin_path.exists() and self.offset_path.exists()):
            return

        expected_offset = 0
        with open(self.offset_path, "rb") as off_f, \
             open(self.bin_path, "rb") as bin_f:
            while True:
                off_bytes = off_f.read(OFFSET_SIZE)
                if len(off_bytes) < OFFSET_SIZE:
                    break
                offset, byte_len = struct.unpack(OFFSET_FORMAT, off_bytes)
                if offset != expected_offset:
                    bin_f.seek(offset)
                raw = bin_f.read(byte_len)
                if len(raw) < byte_len:
                    break
                expected_offset = offset + byte_len

                doc_id, num_terms, _ = struct.unpack_from(DOC_HEADER_FORMAT, raw, 0)
                cursor = DOC_HEADER_SIZE
                terms = []
                for _ in range(num_terms):
                    word_id, tf, title_tf, author_tf, num_pos = struct.unpack_from(TERM_HEADER_FORMAT, raw, cursor)
                    cursor += TERM_HEADER_SIZE
                    pos_byte_len = num_pos * 2
                    if unpack_positions:
                        positions = list(struct.unpack_from(f"<{num_pos}H", raw, cursor)) if num_pos > 0 else []
                        terms.append((word_id, tf, title_tf, author_tf, positions))
                    else:
                        terms.append((word_id, tf, title_tf, author_tf, raw[cursor:cursor + pos_byte_len]))
                    cursor += pos_byte_len
                yield doc_id, terms

if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    index_dir = project_root / "index"

    lex = Lexicon(index_dir=str(index_dir))
    vocab_size = lex.load()
    print(f"Loaded lexicon with {vocab_size} words.")

    fwd = ForwardIndex(index_dir=str(index_dir))
    doc_info_path = index_dir / "doc_info.jsonl"

    if doc_info_path.exists():
        count = fwd.build_from_doc_info(str(doc_info_path), lex)
        print(f"Built forward index for {count} documents.")
        if count > 0:
            sample = fwd.get_document_hits(0)
            print(f"DocID 0 unique terms: {len(sample['terms'])}")
            for t in sample["terms"][:5]:
                print(f"  word_id={t['word_id']} ({lex.get_word(t['word_id'])}): {t}")
