import { useRef, useState } from "react";
import SearchBar from "./components/SearchBar.jsx";
import ResultCard from "./components/ResultCard.jsx";
import Skeleton from "./components/Skeleton.jsx";
import { searchPapers } from "./api.js";

const EXAMPLES = ["graph neural networks", "reinforcement learning robot", "quantum error correction", "federated learning privacy"];

export default function App() {
  const [query, setQuery] = useState("");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const abortRef = useRef(null);

  const runSearch = async (q) => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setQuery(q);
    setLoading(true);
    setError("");
    try {
      const res = await searchPapers({ q, signal: controller.signal });
      setData(res);
    } catch (err) {
      if (err.name !== "AbortError") setError(err.message || "Search failed");
    } finally {
      if (abortRef.current === controller) setLoading(false);
    }
  };

  const hasSearched = data !== null || loading || error;
  const maxScore = data?.results?.[0]?.score || 0;

  return (
    <div className={`app ${hasSearched ? "app--results" : "app--home"}`}>
      <div className="aurora" aria-hidden="true">
        <span /><span /><span />
      </div>

      <header className="hero">
        <button className="brand" onClick={() => { setData(null); setQuery(""); setError(""); }}>
          <span className="brand__logo">⌕</span>
          <span className="brand__name">arXiv<span>CS</span> Search</span>
        </button>
        {!hasSearched && (
          <>
            <h1 className="hero__title">
              Find the paper you need<br />
              <span className="gradient-text">in milliseconds.</span>
            </h1>
            <p className="hero__sub">75,000 Computer Science papers · 40 categories · 2010–2025</p>
          </>
        )}
        <SearchBar value={query} onChange={setQuery} onSubmit={runSearch} loading={loading} compact={hasSearched} />
        {!hasSearched && (
          <div className="examples">
            {EXAMPLES.map((ex) => (
              <button key={ex} className="chip" onClick={() => runSearch(ex)}>{ex}</button>
            ))}
          </div>
        )}
      </header>

      {hasSearched && (
        <main className="results">
          {error && <div className="alert">⚠️ {error}. Is the backend running on port 8000?</div>}
          {data && !loading && (
            <div className="results__stats">
              <strong>{data.total.toLocaleString()}</strong> results for “{data.query}”
              <span className="results__time">{data.took_ms} ms</span>
              {data.unknown_terms?.length > 0 && (
                <span className="results__unknown">not in index: {data.unknown_terms.join(", ")}</span>
              )}
            </div>
          )}
          {loading && <Skeleton />}
          {!loading && data?.results?.map((r, i) => (
            <ResultCard key={r.doc_id} result={r} rank={(data.page - 1) * data.page_size + i + 1} maxScore={maxScore} index={i} />
          ))}
          {!loading && data && data.total === 0 && (
            <div className="empty">
              <div className="empty__icon">🔭</div>
              <p>No papers matched. Try fewer or different words.</p>
            </div>
          )}
        </main>
      )}

      <footer className="footer">CS-250 DSA Project · Hashir · Haroon · Jawad · Data: arXiv (CC0)</footer>
    </div>
  );
}
