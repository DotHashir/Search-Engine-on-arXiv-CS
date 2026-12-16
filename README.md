# The arXiv CS Library — Search Engine

A search engine over **75,000 arXiv Computer Science papers**, built from scratch with custom data structures (document index, lexicon, forward index, inverted index and barrels) and **no database**. It ranks with BM25F plus phrase-proximity and metadata signals, can expand queries semantically with GloVe word vectors, suggests completions from a Trie in well under a millisecond, and lets users add new papers that are searchable immediately. It is the semester project for **CS-250: Data Structures and Algorithms** at NUST (SEECS).

**Live demo:** https://search-engine-on-arxiv-cs.onrender.com *(1,000-paper demo subset on Render free tier; full 75,000-paper index runs locally)*

## Features

- **BM25F ranking** with title and author weighting
- **Multi-word search** with coverage and proximity ranking (words need not be adjacent)
- **Metadata ranking:** recency, published status (DOI / journal reference), revisions, category match
- **Semantic search:** GloVe-based query expansion (the "Related concepts" toggle)
- **Trie autocomplete** (< 1 ms per suggestion)
- **Dynamic document addition:** JSON / JSONL / text upload and manual entry, non-blocking, searchable immediately
- **Year and category filters**, pagination, query-term highlighting
- **Frontend:** category bookshelf, paper thumbnails, full paper-page viewer (arXiv-style), copy citation / BibTeX, live preview when contributing a paper

## Architecture

```text
data/arxiv_cs_subset.jsonl(.gz)
        │
        ▼
  doc_index  ──►  lexicon  ──►  forward index  ──►  inverted index  ──►  barrels
 (doc_index.py)  (lexicon.py)  (forward_index.py)   (inverted_index.py)   (barrels.py)
        │            │               │                                        │
        └────────────┴───────┬───────┴────────────────────────────────────────┘
                             ▼
        ┌─────────────────────────────────────────────────────────────┐
        │ search.py       BM25F + coverage + proximity + metadata     │
        │ semantic.py     GloVe query expansion (index/embeddings.npy)│
        │ autocomplete.py Trie of lexicon words, top 5 per node       │
        │ ingest.py       background worker that adds new documents   │
        └─────────────────────────────────────────────────────────────┘
                             ▼
              api/main.py  (FastAPI, one shared set of indexes)
                             ▼
              frontend/    (React + Vite, talks to /api/*)
```

If no GloVe file is present in `data/glove/`, the engine runs without query expansion (`/api/health` reports `"semantic": false`) and `build_all.py` skips the embeddings step.

## Quick Start

Windows PowerShell commands (Python 3.10+ and Node.js 18+ required):

```powershell
pip install -r requirements.txt

python scripts/build_all.py            # 1,000-paper sample, builds everything into index/
python scripts/build_all.py --full     # all 75,000 papers (plug the laptop in)

uvicorn api.main:app --port 8000

cd frontend; npm install; npm run dev  # then open http://localhost:5173
```

`build_all.py` runs the five builders in order (doc index, lexicon, forward index, inverted index, barrels), checks the barrels against the inverted index, and prints time and peak RAM per step plus a summary against the 2 GB limit. Other flags: `--index-dir PATH`, `--clean` (delete the index folder first, asks for confirmation unless `--yes`), `--glove PATH`.

**Semantic search out of the box:** pre-filtered 100d GloVe vectors for the arXiv CS vocabulary are bundled in `data/embeddings/` (~25 MB), so `python scripts/build_all.py` (both sample and `--full`) automatically enables semantic search with no extra download. To rebuild from a fresh GloVe file instead, download `glove.2024.wikigiga.100d.zip` (or `glove.6B.zip`) from [Stanford NLP](https://nlp.stanford.edu/projects/glove/), extract the 100d `.txt` file into `data/glove/`, and re-run `build_all.py`.

The API reads the `INDEX_DIR` environment variable (default `<project>/index`) and must run with a **single worker** (the indexes are shared in memory). If `frontend/dist` exists (`npm run build`), the API also serves it at `/`.

## API Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/search` | Ranked search. Query params: `q` (required, 1–200 chars), `page`, `page_size` (1–50), `semantic`, `year_from`, `year_to`, `category` |
| GET | `/api/autocomplete?prefix=` | Up to 5 completions: `{"suggestions": [...], "took_ms": ...}` |
| GET | `/api/document/{doc_id}` | Full record of one paper (`url` is null for locally added papers) |
| POST | `/api/add/json` | Upload a `.json` / `.jsonl` file (multipart field `file`, max 20 MB) → `{"job_id"}` |
| POST | `/api/add/text` | Upload a `.txt` file (first line = title, rest = abstract) → `{"job_id"}` |
| POST | `/api/add/manual` | JSON body `{title, abstract, authors, categories}` → `{"job_id"}` |
| GET | `/api/add/status/{job_id}` | Job state: `queued`, `running`, `done` or `failed`, with `doc_ids`, `skipped_duplicates`, `took_ms`, `error` |
| GET | `/api/health` | `{"status", "documents", "words", "semantic", "barrels"}` |

Validation errors return 400 (or 422 for bad query parameters), unknown ids 404, oversized uploads 413. Interactive documentation is at `/docs` while the server runs.

## Testing

```powershell
python -m unittest discover tests -v
```

| File | Covers |
|------|--------|
| `tests/test_autocomplete.py` | Trie ranking (df, then alphabetical), max 5 results, empty and unknown prefixes, live inserts, normalisation, concurrent readers and a writer, timing |
| `tests/test_barrels.py` | Size-balanced partitioning, exact equality with `InvertedIndex`, short barrels, LRU cache bound, multi-word intersection, dynamic adds, delta merging, persistence, concurrent reads during merge |
| `tests/test_ingest.py` | JSON / JSONL / text / manual ingestion, immediate searchability, autocomplete updates, duplicates, validation errors, async job flow, searches during a batch, merge identity, one-document timing |
| `tests/test_search.py` | BM25F title/author weighting, multi-word coverage & proximity, category boost, year/category filters, pagination, query cache, LaTeX author cleaning, GloVe semantic expansion, speed limits |

All four test files build their own small synthetic index in a temp folder, so they do not need `index/`.

## Performance

Measured by `scripts/benchmark.py` over the full **75,000-paper** index (`204,167` words, semantic search enabled, cold ranking with result cache cleared). Full report in [docs/benchmark_results.md](docs/benchmark_results.md):

| Measure | Measured (Avg / Max) | Limit | Result |
|---------|----------------------|-------|--------|
| Single-word query (100 runs) | 11.13 ms / 33.93 ms | < 500 ms | Pass |
| Multi-word query, 2–5 words (100 runs) | 87.13 ms / 161.78 ms | < 1,500 ms | Pass |
| Worst case: 5 most common words | 250.46 ms / 275.78 ms | < 1,500 ms | Pass |
| Semantic multi-word query (30 runs) | 176.15 ms / 286.12 ms | < 1,500 ms | Pass |
| Autocomplete `suggest()` (1,000 runs) | 0.01 ms / 0.09 ms | < 100 ms | Pass |
| Add one document (searchable immediately) | 1.12 s | < 60 s | Pass |
| RAM (whole process, incl. GloVe embeddings) | 205 MB | ≤ 2,048 MB | Pass |

## Project Structure

```text
.
├── api/
│   └── main.py                    # FastAPI backend (single worker), serves frontend/dist if built
├── data/
│   ├── arxiv_cs_sample.jsonl      # 1,000-paper sample for quick testing (~1.9 MB)
│   ├── arxiv_cs_subset.jsonl.gz   # Compressed full 75,000-paper CS subset tracked in Git (~46 MB)
│   ├── arxiv_cs_subset.jsonl      # Uncompressed full subset (~138 MB, gitignored)
│   ├── embeddings/                # Pre-filtered 100d GloVe vectors for the arXiv CS vocabulary (~25 MB, tracked)
│   └── glove/                     # Optional: raw 100d GloVe .txt file if rebuilding from scratch (not tracked)
├── docs/
│   ├── proposal.md                # Submitted project proposal
│   ├── requirements.md            # Course project specification & grading criteria
│   └── benchmark_results.md       # Written by scripts/benchmark.py
├── frontend/                      # React + Vite app (src/components, api.js, cite.js, styles.css)
├── index/                         # Generated index & metadata files (gitignored)
│   └── barrels/                   # Generated barrel files (see "Barrels" below)
├── scripts/
│   ├── build_all.py               # One-command index build with timing and RAM report
│   └── benchmark.py               # Query / autocomplete / ingestion benchmarks
├── src/
│   ├── autocomplete.py            # AutocompleteTrie: top-5 per node, thread-safe, live inserts
│   ├── barrels.py                 # BarrelIndex: size-balanced full/short barrels, LRU loading, delta log + merge
│   ├── doc_index.py               # Fixed-width binary DocumentIndex (doc_index.bin + doc_info.jsonl)
│   ├── forward_index.py           # Binary ForwardIndex (forward_index.bin + forward_offsets.bin)
│   ├── ingest.py                  # DocumentIngestor: background worker adding JSON / text / manual documents
│   ├── inverted_index.py          # Binary InvertedIndex (inverted_index.bin + inverted_offsets.bin + delta log)
│   ├── lexicon.py                 # Thread-safe Lexicon mapping unique terms to word_ids with df/cf stats
│   ├── search.py                  # SearchEngine: BM25F, coverage, proximity, metadata ranking, filters
│   ├── semantic.py                # GloVe query expansion (embeddings.npy)
│   └── tokenizer.py               # LaTeX/Unicode-aware CS paper & query tokenizer
├── tests/
│   ├── test_autocomplete.py
│   ├── test_barrels.py
│   ├── test_ingest.py
│   └── test_search.py
├── requirements.txt
├── .gitignore
└── README.md
```

## Team Members (BESE-2025)

| Name | CMS ID | Responsibilities |
|------|--------|------------------|
| Hashir Saleem | 549261 | Dataset, document index, lexicon, forward / inverted index, barrels, search & ranking, semantic search, benchmarks |
| Haroon Ahmed | 553116 | Autocomplete Trie, dynamic document ingestion, FastAPI backend, build script, tests, README |
| Jawad Iqbal | 572633 | React frontend (search UI, autocomplete dropdown, filters, pagination, paper viewer, contribute page) and deployment |

## Component Reference

The sections below document the lower-level indexing components in more detail.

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

### Running Barrel Tests

```bash
python3 -m unittest tests.test_barrels -v
```

`tests/test_barrels.py` builds a small synthetic corpus, runs it through the real `DocumentIndex -> Lexicon -> ForwardIndex -> InvertedIndex` pipeline, and checks barrel partitioning, equality with the inverted index, short barrels, the LRU cache bound, multi-word intersection, dynamic document addition, delta merging, persistence across restarts, and concurrent reads during a merge.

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
