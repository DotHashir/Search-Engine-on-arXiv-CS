# Search Engine on arXiv Computer Science Papers

An advanced search engine built over a curated Computer Science (`cs.*`) subset of the arXiv research paper dataset, developed as the semester project for **CS-250: Data Structures and Algorithms** at NUST (SEECS).

## Team Members (BESE-2025)

| Name | CMS ID |
|------|--------|
| Hashir Saleem | 549261 |
| Haroon Ahmed | 553116 |
| Jawad Iqbal | 572633 |

## Current Project State

The repository currently contains the project proposal, requirements, curated 75,000-paper arXiv Computer Science dataset subset, binary document index, LaTeX-aware text tokenizer, corpus lexicon, binary forward index, binary inverted index, and the barrelled inverted index (full + short barrels with an LRU barrel loader and a non-blocking delta merge):

```text
.
├── data/
│   ├── arxiv_cs_sample.jsonl      # 1,000-paper sample for quick testing & Milestone 2 evaluation (~1.9 MB)
│   ├── arxiv_cs_subset.jsonl.gz   # Compressed full 75,000-paper CS subset tracked in Git (~46 MB)
│   └── arxiv_cs_subset.jsonl      # Uncompressed full 75,000-paper subset (~138 MB, gitignored)
├── docs/
│   ├── proposal.md                # Submitted project proposal
│   └── requirements.md            # Course project specification & grading criteria
├── index/                         # Generated index & metadata files (gitignored)
│   └── barrels/                   # Generated barrel files (see "Barrels" below)
├── src/
│   ├── barrels.py                 # BarrelIndex: size-balanced full/short barrels, LRU loading, delta log + merge
│   ├── doc_index.py               # Fixed-width binary DocumentIndex (doc_index.bin + doc_info.jsonl)
│   ├── forward_index.py           # Binary ForwardIndex (forward_index.bin + forward_offsets.bin)
│   ├── inverted_index.py          # Binary InvertedIndex (inverted_index.bin + inverted_offsets.bin + delta log)
│   ├── lexicon.py                 # Thread-safe Lexicon mapping unique terms to word_ids with df/cf stats
│   └── tokenizer.py               # LaTeX/Unicode-aware CS paper & query tokenizer
├── .gitignore
└── README.md
```

### Building the Document Index, Lexicon, Forward Index, Inverted Index & Barrels

Run the builders in order on the 1,000-paper sample dataset (generates `doc_index.bin`, `doc_info.jsonl`, `arxiv_id_map.json`, `lexicon.jsonl`, `forward_index.bin`, `forward_offsets.bin`, `inverted_index.bin`, `inverted_offsets.bin`, and the `barrels/` directory inside `index/`):

```bash
python3 src/doc_index.py
python3 src/lexicon.py
python3 src/forward_index.py
python3 src/inverted_index.py
python3 src/barrels.py
```

`src/barrels.py` splits the inverted index into barrels, prints a per-barrel size table, verifies that every word returns exactly the same postings as the monolithic `inverted_index.bin`, and times 1- to 5-word queries.

### Running the Tests

```bash
python3 -m unittest tests.test_barrels -v
```

The tests build a small synthetic corpus, run it through the real `DocumentIndex -> Lexicon -> ForwardIndex -> InvertedIndex` pipeline, and check barrel partitioning, equality with the inverted index, short barrels, the LRU cache bound, multi-word intersection, dynamic document addition, delta merging, persistence across restarts, and concurrent reads during a merge.

### Extracting the Full Dataset After Cloning

Because GitHub enforces a 100 MB single-file limit, the full 75,000-paper dataset is committed as `data/arxiv_cs_subset.jsonl.gz` (~46 MB), while the uncompressed `.jsonl` file is ignored by Git. After cloning, decompress it with:

```bash
gzip -dk data/arxiv_cs_subset.jsonl.gz
```

## Barrels

Barrels follow Sections 4.2.6, 4.2.7 and 4.5 of Brin & Page, *The Anatomy of a Large-Scale Hypertextual Web Search Engine*. The inverted index is divided into small files so that a query only ever touches the few kilobytes it needs and the whole index never has to sit in RAM.

### How the inverted index is divided

- The word_id space (`0..V-1`, alphabetical) is cut into **contiguous ranges**; each range is one barrel (default: 32 barrels).
- Range boundaries are chosen so that every barrel holds roughly the **same number of posting bytes** (size-balanced), not the same number of words. Word frequencies are very skewed, so equal word counts would give wildly unequal barrels.
- Two barrel sets are written, as in the paper:
  - **Full barrels** contain every posting of every word.
  - **Short barrels** contain only postings where the word occurs in the **title** (`title_tf > 0`). Search checks these first and falls back to the full barrels only when they do not produce enough matches.
- The posting byte layout is identical to `inverted_index.py` (`doc_id, tf, title_tf, author_tf, num_pos, positions`), so postings can be read by the existing unpackers and ranking code.

### On-disk layout (`index/barrels/`)

| File | Contents |
|------|----------|
| `barrels_meta.json` | Barrel count, vocabulary size, boundary word_ids, whether short barrels exist |
| `full_barrel_NNN.bin` / `short_barrel_NNN.bin` | Concatenated posting lists, one per word, sorted by `doc_id` |
| `full_offsets_NNN.bin` / `short_offsets_NNN.bin` | One 16-byte entry per word in the barrel: `offset (uint64), byte_length (uint32), df (uint32)` |
| `barrels_delta.bin` | Append-only log of postings from dynamically added documents (exists only until merged) |

### How a word is loaded

1. `barrel_of(word_id)` does a binary search over the boundary list to find the barrel.
2. The barrel's small offset table is looked up (loaded lazily on first use and kept in an LRU cache of at most `max_cached_barrels`, default 8).
3. The word's local index gives `(offset, byte_length)`, and **one `pread()`** fetches exactly that word's postings. No scanning and no loading of the rest of the barrel.
4. Any postings from the delta log for that word are appended (they always have larger `doc_id`s, so the list stays sorted).

`find_matching_docs(word_ids)` implements the paper's query flow (Fig. 4): intersect the doc lists of all query words in the short barrels, and fall back to the full barrels if fewer than `min_results` documents match. Words do not have to be adjacent.

### Dynamic content and barrels

New documents (JSON file, plain text file, or manual entry) are indexed with `BarrelIndex.add_documents(...)`, which takes the same `forward_terms` that `ForwardIndex.add_document(s)` returns. The postings go to the delta log (RAM + disk) in time proportional to the new document's unique words, and are visible to searches immediately. `merge_delta()` later folds the delta into the barrels: only affected barrels are rewritten (new words extend the last barrel), the heavy work is done outside the lock, and readers keep a consistent view throughout, so updates never block searches.

### Measured results (synthetic 75,000-document corpus, 58,506 words, 11.4M postings)

| Measure | Result | Requirement |
|---------|--------|-------------|
| Barrel build time | ~3.4 s | n/a |
| Barrel size balance | ~4.2 MB per full barrel (min 3.3 MB, max 5.1 MB) | n/a |
| Single-word query (most frequent word, 75k postings) | ~23 ms | < 500 ms |
| 5-word AND query (five most frequent words) | ~95 ms | < 1.5 s |
| Process memory (peak RSS, lexicon + barrels loaded) | ~21 MB | ≤ 2 GB |
| Add one document (visible to search) | ~1 ms | < 1 minute |
| Merge delta into barrels | ~40 ms | n/a |

### Example usage

```python
from src.inverted_index import InvertedIndex
from src.barrels import BarrelIndex

barrels = BarrelIndex("index")                              # loads barrels_meta.json + any delta log
barrels.build_from_inverted_index(InvertedIndex("index"))   # (re)build barrels from inverted_index.bin

barrels.get_posting_tuples(word_id)                         # [(doc_id, tf, title_tf, author_tf), ...]
barrels.get_posting_tuples(word_id, short_only=True)        # title hits only
barrels.get_postings(word_id)                               # full dicts incl. positions
barrels.find_matching_docs([w1, w2, w3])                    # docs containing all words

barrels.add_documents([(doc_id, forward_terms)])            # dynamic add
barrels.merge_delta()                                       # fold delta into barrels
```

## Dataset Details

- **Source:** [Cornell University arXiv Dataset (Kaggle)](https://www.kaggle.com/datasets/Cornell-University/arxiv) (`arxiv-metadata-oai-snapshot.json`)
- **Format:** JSON Lines (`data/arxiv_cs_subset.jsonl`), 1 record per line
- **Records:** 75,000 papers
- **Median Abstract Length:** 170 words (minimum 80 words)
- **Year Range:** 2010–2025
- **Categories:** 40 `cs.*` categories (155 total including cross-listed categories)

### Record Schema

Each line in `data/arxiv_cs_subset.jsonl` is a JSON object containing:

- `id`: arXiv identifier (e.g., `"2503.16286"`)
- `title`: Paper title
- `abstract`: Full paper abstract
- `authors` & `authors_parsed`: Author names
- `categories`: Space-separated arXiv category tags (e.g., `"cs.LG"`)
- `versions`: List of version objects with `version` and `created` timestamps
- `update_date`: Last updated date (`YYYY-MM-DD`)
- `journal-ref`, `doi`, `comments`, `report-no`, `submitter`, `license`

### Dataset License & Attribution

The arXiv metadata snapshot is provided by **arXiv** and **Cornell University** under the [CC0 1.0 Universal (Public Domain Dedication)](https://creativecommons.org/publicdomain/zero/1.0/) license. Only paper metadata and abstracts are used in this project.
