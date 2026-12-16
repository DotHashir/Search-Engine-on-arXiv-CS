"""
Semantic search: query expansion with pre-trained GloVe word vectors.

The pre-trained vectors only provide word coordinates; all matching logic below is implemented by us:

1. Build step (run once): stream the GloVe text file and keep ONLY words that exist in our Lexicon.
   Vectors are L2-normalised and stored as float16 in index/embeddings.npy, with the word list in
   index/embedding_vocab.json. For 75,000 papers this is ~70k words x 100 dims x 2 bytes, about 14 MB,
   instead of the 400,000-word, 160 MB original.
2. Query time: for every query word, cosine similarity with every vocabulary vector is one
   matrix-vector product (vectors are unit length, so dot product = cosine). The most similar words
   above a threshold become extra query terms. For multi-word queries the normalised mean of the
   query vectors ("concept vector") is also expanded, which captures the meaning of the phrase
   (e.g. "car crash" -> "accident").
3. Expansion terms are returned with weights below 1.0 (weight = similarity * EXPANSION_WEIGHT), so
   SearchEngine scores documents with the typed words higher than documents with only synonyms.

Usage:
    python src/semantic.py                                           # auto-detects data/glove/*.txt if needed, then demo
    python src/semantic.py --glove path/to/glove.txt                 # build from a specific file + demo
"""

import argparse
import json
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

try:
    from src.lexicon import Lexicon
    from src.tokenizer import STOPWORDS
except ImportError:
    from lexicon import Lexicon
    from tokenizer import STOPWORDS

EMBEDDINGS_FILE = "embeddings.npy"
VOCAB_FILE = "embedding_vocab.json"
GLOVE_DIR = Path("data") / "glove"
PREFERRED_GLOVE_FILES = (
    "wiki_giga_2024_100_MFT20_vectors_seed_2024_alpha_0.75_eta_0.05.050_combined.txt",
    "glove.6B.100d.txt",
)


def find_glove_file(glove_dir: Path) -> Optional[Path]:
    """Return a GloVe .txt file from glove_dir, preferring known 100d filenames."""
    if not glove_dir.is_dir():
        return None
    for name in PREFERRED_GLOVE_FILES:
        candidate = glove_dir / name
        if candidate.is_file():
            return candidate
    txt_files = sorted(p for p in glove_dir.glob("*.txt") if p.is_file())
    return txt_files[0] if txt_files else None

NEIGHBOURS_PER_WORD = 3      # synonyms added per query word
NEIGHBOURS_CONCEPT = 3       # extra words from the whole-query concept vector
MIN_SIMILARITY = 0.62        # cosine threshold; below this neighbours are usually unrelated
EXPANSION_WEIGHT = 0.6       # an expansion term counts at most 60% of a typed word
MIN_DF = 3                   # ignore rare words (typos, names) as expansions
MAX_EXPANSIONS = 8


def build_embeddings(glove_path: str, lexicon: Lexicon, index_dir: str) -> Tuple[int, float]:
    """
    Streams a GloVe .txt file (word v1 v2 ... vd per line) and saves vectors only for words in the
    lexicon. Returns (words_kept, seconds). Memory stays small because nothing else is kept.
    """
    t0 = time.perf_counter()
    words: List[str] = []
    vectors: List[np.ndarray] = []
    seen = set()
    dim: Optional[int] = None
    with open(glove_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            word, _, rest = line.rstrip().partition(" ")
            if not rest or word in seen or lexicon.get_word_id(word) is None:
                continue
            vec = np.fromstring(rest, dtype=np.float32, sep=" ")
            if vec.size == 0:
                continue
            if dim is None:
                dim = vec.shape[0]
            if vec.shape[0] != dim:
                continue
            norm = float(np.linalg.norm(vec))
            if norm == 0.0:
                continue
            seen.add(word)
            words.append(word)
            vectors.append(vec / norm)

    if not words:
        raise ValueError(f"No lexicon words found in {glove_path}; is it a GloVe text file?")
    matrix = np.vstack(vectors).astype(np.float16)
    out = Path(index_dir)
    np.save(out / EMBEDDINGS_FILE, matrix)
    with open(out / VOCAB_FILE, "w", encoding="utf-8") as f:
        json.dump(words, f)
    return len(words), time.perf_counter() - t0


def build_embeddings_from_prebuilt(prebuilt_dir: str, lexicon: Lexicon, index_dir: str) -> Tuple[int, float]:
    """
    Filters a pre-filtered GloVe bundle (embeddings.npy + embedding_vocab.json) down to words
    present in the given lexicon and writes them to index_dir. Lets deployments and fresh clones
    enable semantic search without downloading the full ~1.6 GB GloVe text file.
    """
    t0 = time.perf_counter()
    src = Path(prebuilt_dir)
    src_matrix = np.load(src / EMBEDDINGS_FILE)
    with open(src / VOCAB_FILE, "r", encoding="utf-8") as f:
        src_words: List[str] = json.load(f)

    keep_rows: List[int] = []
    keep_words: List[str] = []
    for i, word in enumerate(src_words):
        if lexicon.get_word_id(word) is not None:
            keep_rows.append(i)
            keep_words.append(word)

    if not keep_rows:
        raise ValueError(f"No lexicon words found in prebuilt embeddings at {src}")

    out = Path(index_dir)
    np.save(out / EMBEDDINGS_FILE, src_matrix[keep_rows].astype(np.float16))
    with open(out / VOCAB_FILE, "w", encoding="utf-8") as f:
        json.dump(keep_words, f)
    return len(keep_words), time.perf_counter() - t0


class SemanticExpander:
    """Finds conceptually similar lexicon words for query words (cosine similarity over GloVe)."""

    def __init__(self, index_dir: str = "index", lexicon: Optional[Lexicon] = None):
        index_path = Path(index_dir)
        # Stored as float16 on disk (half the size); converted to float32 in RAM because CPU
        # matrix-vector products are much faster in float32 (~28 MB for 70k words x 100 dims).
        self.matrix = np.load(index_path / EMBEDDINGS_FILE).astype(np.float32)
        with open(index_path / VOCAB_FILE, "r", encoding="utf-8") as f:
            self.words: List[str] = json.load(f)
        self.word_to_row: Dict[str, int] = {w: i for i, w in enumerate(self.words)}
        self.lexicon = lexicon
        # Words that must never be suggested as expansions
        allowed = np.ones(len(self.words), dtype=bool)
        for i, w in enumerate(self.words):
            if w in STOPWORDS or w.isdigit() or len(w) < 3:
                allowed[i] = False
            elif lexicon is not None:
                wid = lexicon.get_word_id(w)
                if wid is None or lexicon.df[wid] < MIN_DF:
                    allowed[i] = False
        self.allowed = allowed

    @staticmethod
    def available(index_dir: str = "index") -> bool:
        p = Path(index_dir)
        return (p / EMBEDDINGS_FILE).exists() and (p / VOCAB_FILE).exists()

    def vector(self, word: str) -> Optional[np.ndarray]:
        row = self.word_to_row.get(word)
        return None if row is None else self.matrix[row].astype(np.float32)

    def _top_similar(self, query_vec: np.ndarray, k: int, exclude: Iterable[str]) -> List[Tuple[str, float]]:
        sims = self.matrix @ query_vec.astype(np.float32)                # cosine for unit vectors
        sims[~self.allowed] = -1.0
        for w in exclude:
            row = self.word_to_row.get(w)
            if row is not None:
                sims[row] = -1.0
        k = min(k, sims.shape[0])
        top = np.argpartition(-sims, k - 1)[:k] if k < sims.shape[0] else np.arange(sims.shape[0])
        top = top[np.argsort(-sims[top])]
        return [(self.words[i], float(sims[i])) for i in top if sims[i] >= MIN_SIMILARITY]

    def most_similar(self, word: str, k: int = 10) -> List[Tuple[str, float]]:
        vec = self.vector(word)
        return [] if vec is None else self._top_similar(vec, k, exclude=[word])

    def expand(self, words: Sequence[str]) -> Dict[str, float]:
        """
        Returns {expansion_word: weight} for the given (already tokenized) query words.
        Weights are in (0, EXPANSION_WEIGHT]; typed words themselves are not included.
        """
        typed = [w for w in words if w not in STOPWORDS]
        vecs = [(w, self.vector(w)) for w in typed]
        vecs = [(w, v) for w, v in vecs if v is not None]
        expansions: Dict[str, float] = {}
        exclude = set(words)

        def add(word: str, sim: float) -> None:
            weight = round(EXPANSION_WEIGHT * sim, 4)
            if weight > expansions.get(word, 0.0):
                expansions[word] = weight

        for w, v in vecs:
            for word, sim in self._top_similar(v, NEIGHBOURS_PER_WORD, exclude):
                add(word, sim)
        if len(vecs) > 1:
            concept = np.mean([v for _, v in vecs], axis=0)
            concept /= max(float(np.linalg.norm(concept)), 1e-9)
            for word, sim in self._top_similar(concept, NEIGHBOURS_CONCEPT, exclude):
                add(word, sim)

        best = sorted(expansions.items(), key=lambda kv: -kv[1])[:MAX_EXPANSIONS]
        return dict(best)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build / test GloVe-based semantic query expansion")
    project_root = Path(__file__).resolve().parent.parent
    parser.add_argument("--glove", help="path to a GloVe .txt file (builds the embeddings)")
    parser.add_argument("--index-dir", default=str(project_root / "index"))
    args = parser.parse_args()

    lex = Lexicon(args.index_dir)
    lex.load()
    if args.glove:
        kept, secs = build_embeddings(args.glove, lex, args.index_dir)
        size_mb = (Path(args.index_dir) / EMBEDDINGS_FILE).stat().st_size / (1024 * 1024)
        print(f"Kept {kept:,} of {len(lex):,} lexicon words with vectors in {secs:.1f}s ({size_mb:.1f} MB)")
    elif not SemanticExpander.available(args.index_dir):
        default = find_glove_file(project_root / GLOVE_DIR)
        if default is None:
            raise SystemExit(f"No embeddings yet. Put a GloVe .txt file in {GLOVE_DIR} or run: python src/semantic.py --glove <path>")
        kept, secs = build_embeddings(str(default), lex, args.index_dir)
        print(f"Built embeddings from {default}: {kept:,} words in {secs:.1f}s")

    exp = SemanticExpander(args.index_dir, lex)
    for q in (["car"], ["neural", "network"], ["fast"], ["security"], ["robot", "navigation"], ["image", "recognition"]):
        t0 = time.perf_counter()
        result = exp.expand(q)
        print(f"{' '.join(q):<22} -> {result}  ({(time.perf_counter() - t0) * 1000:.1f} ms)")
