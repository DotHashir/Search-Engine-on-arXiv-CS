"""
Autocomplete: a prefix Trie over the lexicon, ranked by document frequency.

Design summary
--------------
* Every node stores its own best `top_k` completions (words), already sorted by
  (-df, word). suggest() therefore walks one node per prefix character and returns a slice;
  its cost depends on the prefix length only, never on the vocabulary size. A 1-letter prefix
  over 200,000 words is as cheap as any other prefix.
* Bulk build inserts words in rank order (df descending, then alphabetical), so each node's list
  is simply the first `top_k` words that reach it and no sorting is needed.
* insert(word, df) keeps the lists correct for new words and for df values that grow (what a
  dynamic document addition does). A df that would shrink is ignored.
* Thread-safety: writers hold a lock and replace a node's `top` list with a new list
  (copy-on-write) instead of mutating it, so suggest() needs no lock and always sees a
  complete list, even while documents are being added.
"""

import random
import threading
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional

try:
    from src.lexicon import Lexicon
    from src.tokenizer import TOKEN_RE, clean_text
except ImportError:
    from lexicon import Lexicon
    from tokenizer import TOKEN_RE, clean_text


class _Node:
    __slots__ = ("children", "top")

    def __init__(self) -> None:
        self.children: Optional[Dict[str, "_Node"]] = None  # created lazily (most nodes are leaves)
        self.top: List[str] = []                           # best completions below this node, best first


def normalize_prefix(prefix: str) -> str:
    """
    Normalises a typed prefix the same way the tokenizer normalises indexed text
    (accent folding, LaTeX stripping, lowercasing). Only the last word is kept, because that is
    the word being typed. Returns "" when there is nothing to complete (empty input, or the
    user already finished the word by typing a trailing space).
    """
    if not prefix or prefix != prefix.rstrip():
        return ""
    tokens = TOKEN_RE.findall(clean_text(prefix))
    return tokens[-1] if tokens else ""


class AutocompleteTrie:
    def __init__(self, top_k: int = 5):
        if top_k < 1:
            raise ValueError("top_k must be >= 1")
        self.top_k = top_k
        self._root = _Node()
        self._df: Dict[str, int] = {}          # word -> df, used to order the per-node lists
        self._lock = threading.RLock()         # serialises writers; readers do not need it

    def __len__(self) -> int:
        return len(self._df)

    def __contains__(self, word: str) -> bool:
        return word in self._df

    # ----------------------------- building -------------------------------- #
    @classmethod
    def from_lexicon(cls, lexicon: Lexicon, top_k: int = 5) -> "AutocompleteTrie":
        # Builds the Trie from an already loaded Lexicon (id_to_word + df arrays).
        trie = cls(top_k=top_k)
        trie.build(zip(lexicon.id_to_word, lexicon.df))
        return trie

    def build(self, items: Iterable[tuple]) -> int:
        """
        Replaces the content with the given (word, df) pairs. Words are inserted best-first so
        each node just appends until it holds top_k words. Returns the number of words.
        """
        with self._lock:
            root = _Node()
            dfs: Dict[str, int] = {}
            for word, df in items:
                word = word.strip().lower()
                if word and df > dfs.get(word, -1):
                    dfs[word] = int(df)
            k = self.top_k
            for word in sorted(dfs, key=lambda w: (-dfs[w], w)):
                node = root
                for ch in word:
                    if node.children is None:
                        node.children = {}
                    nxt = node.children.get(ch)
                    if nxt is None:
                        nxt = node.children[ch] = _Node()
                    node = nxt
                    if len(node.top) < k:
                        node.top.append(word)
            self._root = root
            self._df = dfs
            return len(dfs)

    # ----------------------------- updating -------------------------------- #
    def insert(self, word: str, df: int = 1) -> bool:
        """
        Adds a word, or raises its df if it is already present, so that it shows up in
        suggestions immediately. A df lower than the stored one is ignored.
        Returns True if anything changed.
        """
        word = word.strip().lower()
        if not word:
            return False
        df = int(df)
        with self._lock:
            old = self._df.get(word)
            if old is not None and df <= old:
                return False
            self._df[word] = df
            dfs, k = self._df, self.top_k
            key = lambda w: (-dfs[w], w)

            node = self._root
            for ch in word:
                if node.children is None:
                    node.children = {}
                nxt = node.children.get(ch)
                if nxt is None:
                    nxt = node.children[ch] = _Node()
                node = nxt

                top = node.top
                if word not in top and len(top) >= k and key(word) > key(top[-1]):
                    continue  # not good enough for this node's list
                # Copy-on-write: build the new list, then swap it in with one assignment.
                new_top = [w for w in top if w != word]
                new_top.append(word)
                new_top.sort(key=key)
                node.top = new_top[:k]
            return True

    def insert_many(self, items: Iterable[tuple]) -> int:
        # Inserts (word, df) pairs, e.g. the new words of an added document. Returns the changes.
        with self._lock:
            return sum(1 for word, df in items if self.insert(word, df))

    # ----------------------------- querying -------------------------------- #
    def suggest(self, prefix: str, k: int = 5) -> List[str]:
        """
        Up to k completions of the prefix (at most top_k), ranked by df descending and then
        alphabetically. The prefix is normalised with the tokenizer's clean_text.
        """
        word = normalize_prefix(prefix)
        if not word or k < 1:
            return []
        node = self._root
        for ch in word:
            children = node.children
            if not children:
                return []
            node = children.get(ch)
            if node is None:
                return []
        return node.top[:k]


if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    lexicon_path = project_root / "index" / "lexicon.jsonl"

    if not lexicon_path.exists():
        print(f"Missing {lexicon_path}. Run src/doc_index.py and src/lexicon.py first.")
    else:
        lex = Lexicon(index_dir=str(project_root / "index"))
        lex.load()

        t0 = time.perf_counter()
        trie = AutocompleteTrie.from_lexicon(lex)
        print(f"Built Trie over {len(trie):,} words in {time.perf_counter() - t0:.2f}s")

        # 1,000 random prefixes of 1..5 letters taken from random lexicon words
        rng = random.Random(250)
        prefixes = []
        for _ in range(1000):
            w = lex.id_to_word[rng.randrange(len(lex))]
            prefixes.append(w[:rng.randint(1, min(5, len(w)))])

        times_ms = []
        for p in prefixes:
            t = time.perf_counter()
            trie.suggest(p)
            times_ms.append((time.perf_counter() - t) * 1000)
        avg_ms, max_ms = sum(times_ms) / len(times_ms), max(times_ms)
        print(f"suggest() over {len(prefixes)} random prefixes: avg {avg_ms:.4f} ms, max {max_ms:.4f} ms "
              f"({'OK' if max_ms < 100 else 'TOO SLOW'}, limit 100 ms)")

        print("\nExample suggestions:")
        for p in ("gra", "neu", "qua", "rein"):
            print(f"  {p!r:8} -> {trie.suggest(p)}")
