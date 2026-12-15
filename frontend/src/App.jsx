import { useEffect, useRef, useState } from "react";
import SearchBar from "./components/SearchBar.jsx";
import ResultCard from "./components/ResultCard.jsx";
import Skeleton from "./components/Skeleton.jsx";
import Pagination from "./components/Pagination.jsx";
import Filters from "./components/Filters.jsx";
import AddDocument from "./components/AddDocument.jsx";
import { getHealth, searchPapers } from "./api.js";

const EXAMPLES = ["graph neural networks", "reinforcement learning robot", "quantum error correction", "federated learning privacy"];
const PAGE_SIZE = 10;
const DEFAULT_FILTERS = { semantic: false, category: "", yearFrom: "", yearTo: "" };

// Reads ?q=...&page=...&semantic=1&cat=...&from=...&to=... so searches can be shared and the Back button works.
function readUrl() {
  const p = new URLSearchParams(window.location.search);
  return {
    view: p.get("view") === "add" ? "add" : "search",
    q: p.get("q") || "",
    page: Math.max(1, parseInt(p.get("page") || "1", 10) || 1),
    filters: {
      semantic: p.get("semantic") === "1",
      category: p.get("cat") || "",
      yearFrom: p.get("from") || "",
      yearTo: p.get("to") || "",
    },
  };
}

function writeUrl(q, page, f) {
  const p = new URLSearchParams();
  if (q) p.set("q", q);
  if (page > 1) p.set("page", page);
  if (f.semantic) p.set("semantic", "1");
  if (f.category) p.set("cat", f.category);
  if (f.yearFrom) p.set("from", f.yearFrom);
  if (f.yearTo) p.set("to", f.yearTo);
  const url = p.toString() ? `?${p}` : window.location.pathname;
  if (url !== window.location.search) window.history.pushState(null, "", url);
}

export default function App() {
  const initial = readUrl();
  const [query, setQuery] = useState(initial.q);
  const [filters, setFilters] = useState({ ...DEFAULT_FILTERS, ...initial.filters });
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [view, setView] = useState(initial.view);
  const [health, setHealth] = useState(null);
  const abortRef = useRef(null);

  const refreshHealth = () => getHealth().then(setHealth).catch(() => setHealth(null));
  useEffect(() => { refreshHealth(); }, [view]);

  const runSearch = async (q, page = 1, f = filters, pushUrl = true) => {
    if (!q) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setQuery(q);
    setView("search");
    setLoading(true);
    setError("");
    if (pushUrl) writeUrl(q, page, f);
    try {
      const res = await searchPapers({
        q, page, pageSize: PAGE_SIZE, semantic: f.semantic,
        yearFrom: f.yearFrom, yearTo: f.yearTo, category: f.category, signal: controller.signal,
      });
      setData(res);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err) {
      if (err.name !== "AbortError") setError(err.message || "Search failed");
    } finally {
      if (abortRef.current === controller) setLoading(false);
    }
  };

  // Run the search in the URL on first load, and follow Back/Forward.
  useEffect(() => {
    if (initial.q) runSearch(initial.q, initial.page, filters, false);
    const onPop = () => {
      const s = readUrl();
      setView(s.view);
      setFilters({ ...DEFAULT_FILTERS, ...s.filters });
      if (s.q) runSearch(s.q, s.page, s.filters, false);
      else { setData(null); setQuery(""); }
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const changeFilters = (f) => {
    setFilters(f);
    if (data) runSearch(data.query, 1, f);
  };

  const openAdd = () => {
    setView("add");
    window.history.pushState(null, "", "?view=add");
  };

  const goHome = () => {
    setView("search"); setData(null); setQuery(""); setError("");
    window.history.pushState(null, "", window.location.pathname);
  };

  const hasSearched = view === "add" || data !== null || loading || error;
  const maxScore = data?.results?.[0]?.score || 0;

  return (
    <div className={`app ${hasSearched ? "app--results" : "app--home"}`}>
      <div className="aurora" aria-hidden="true">
        <span /><span /><span />
      </div>

      <header className="hero">
        <button className="brand" onClick={goHome}>
          <span className="brand__logo">⌕</span>
          <span className="brand__name">arXiv<span>CS</span> Search</span>
        </button>
        {!hasSearched && (
          <>
            <h1 className="hero__title">
              Find the paper you need<br />
              <span className="gradient-text">in milliseconds.</span>
            </h1>
            <p className="hero__sub">
              {health ? health.documents.toLocaleString() : "75,000"} Computer Science papers ·{" "}
              {health ? `${health.words.toLocaleString()} indexed words` : "40 categories"} · 2010–2025
              {health && <span className={`status-dot ${health.semantic ? "status-dot--on" : ""}`} title={health.semantic ? "Semantic search ready" : "Semantic search off"} />}
            </p>
          </>
        )}
        <button className={`nav-btn ${view === "add" ? "nav-btn--active" : ""}`} onClick={view === "add" ? goHome : openAdd}>
          {view === "add" ? "← Back to search" : "＋ Add papers"}
        </button>
        <SearchBar value={query} onChange={setQuery} onSubmit={(q) => runSearch(q, 1)} loading={loading} compact={hasSearched} />
        {!hasSearched && (
          <div className="examples">
            {EXAMPLES.map((ex) => (
              <button key={ex} className="chip" onClick={() => runSearch(ex, 1)}>{ex}</button>
            ))}
          </div>
        )}
      </header>

      {view === "add" && <AddDocument onSearch={(q) => runSearch(q, 1)} />}

      {view === "search" && hasSearched && (
        <main className="results">
          <Filters filters={filters} onChange={changeFilters} />
          {error && <div className="alert">⚠️ {error}. Is the backend running on port 8000?</div>}
          {data && !loading && (
            <div className="results__stats">
              <strong>{data.total.toLocaleString()}</strong> results for “{data.query}”
              <span className="results__time">{data.took_ms} ms</span>
              {data.total_pages > 1 && <span>page {data.page} of {data.total_pages.toLocaleString()}</span>}
              {data.unknown_terms?.length > 0 && (
                <span className="results__unknown">not in index: {data.unknown_terms.join(", ")}</span>
              )}
            </div>
          )}
          {data?.expanded_terms?.length > 0 && !loading && (
            <div className="expanded">
              <span className="expanded__label">✨ Also searched for</span>
              {data.expanded_terms.map((t) => <span key={t} className="expanded__chip">{t}</span>)}
            </div>
          )}
          {loading && <Skeleton />}
          {!loading && data?.results?.map((r, i) => (
            <ResultCard
              key={r.doc_id}
              result={r}
              rank={(data.page - 1) * data.page_size + i + 1}
              maxScore={maxScore}
              index={i}
              terms={data.terms || []}
              expanded={data.expanded_terms || []}
            />
          ))}
          {!loading && data && data.total === 0 && (
            <div className="empty">
              <div className="empty__icon">🔭</div>
              <p>No papers matched. Try fewer words, turn on ✨ Semantic, or clear the filters.</p>
            </div>
          )}
          {!loading && data && (
            <Pagination page={data.page} totalPages={data.total_pages} onChange={(p) => runSearch(data.query, p)} />
          )}
        </main>
      )}

      <footer className="footer">CS-250 DSA Project · Hashir · Haroon · Jawad · Data: arXiv (CC0)</footer>
    </div>
  );
}
