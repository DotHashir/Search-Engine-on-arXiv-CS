# Benchmark results

- Date: 2026-12-16 17:04
- Machine: Linux-7.2.5-200.fc44.x86_64-x86_64-with-glibc2.43, Python 3.14.7, 12 logical CPUs
- Index: 75,000 documents, 204,167 words, semantic on
- Engine load time: 1.64 s
- After a short warm-up, every query is timed with the result cache cleared (cold ranking).

| Test | Runs | Avg (ms) | p95 (ms) | Max (ms) | Limit (ms) | Result | Notes |
|---|---|---|---|---|---|---|---|
| Single-word query | 100 | 11.13 | 22.42 | 33.93 | 500 | ✅ Pass |  |
| Multi-word query (2-5 words) | 100 | 87.13 | 110.35 | 161.78 | 1500 | ✅ Pass |  |
| Worst case: 5 most common words | 5 | 250.46 | 275.78 | 275.78 | 1500 | ✅ Pass | `based paper model data results` |
| Semantic multi-word query | 30 | 176.15 | 231.92 | 286.12 | 1500 | ✅ Pass |  |
| Autocomplete suggest() | 1000 | 0.01 | 0.01 | 0.09 | 100 | ✅ Pass | Trie built in 2.02s |
| Add one document | 1 | 1117.90 | 1117.90 | 1117.90 | 60000 | ✅ Pass | searchable immediately |
| RAM (whole process) | | | | 205 MB | 2048 MB | ✅ Pass | at start: 35 MB |
