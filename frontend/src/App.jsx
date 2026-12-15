import { useEffect, useRef, useState } from "react";
import SearchBar from "./components/SearchBar.jsx";
import ResultCard from "./components/ResultCard.jsx";
import Skeleton from "./components/Skeleton.jsx";
import Pagination from "./components/Pagination.jsx";
import Filters from "./components/Filters.jsx";
import AddDocument from "./components/AddDocument.jsx";
import Shelf from "./components/Shelf.jsx";
import CountUp from "./components/CountUp.jsx";
import PaperModal from "./components/PaperModal.jsx";
import { getHealth, searchPapers } from "./api.js";

const EXAMPLES = ["graph neural networks", "reinforcement learning robot", "quantum error correction", "federated learning privacy"];
const TOAST_MS = 2600;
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
  const [toast, setToast] = useState("");
  const [viewing, setViewing] = useState(null); // index of the result open in the paper viewer
  const abortRef = useRef(null);
  const toastTimer = useRef(null);

  const showToast = (msg) => {
    setToast(msg);
    clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(""), TOAST_MS);
  };

  const refreshHealth = () => getHealth().then(setHealth).catch(() => setHealth(null));
  useEffect(() => { refreshHealth(); }, [view]);

  const runSearch = async (q, page = 1, f = filters, pushUrl = true) => {
    if (!q) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setQuery(q);
    setView("search");
    setViewing(null);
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

  const browse = (cat) => {
    const f = { ...filters, category: cat.code };
    setFilters(f);
    runSearch(cat.query, 1, f);
  };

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
    <div className={`app ${hasSearched ? "app--inner" : "app--home"}`}>
      <div className="paper-grain" aria-hidden="true" />

      <header className="masthead">
        <button className="brand" onClick={goHome} aria-label="Home">
          <span className="brand__seal">Σ</span>
          <span className="brand__name">The <em>arXiv</em> CS Library</span>
        </button>
        {hasSearched && (
          <SearchBar value={query} onChange={setQuery} onSubmit={(q) => runSearch(q, 1)} loading={loading} compact />
        )}
        {view === "add" ? (
          <button className="btn btn--ghost nav-btn" onClick={goHome}>
            <span className="btn__arrow btn__arrow--back">←</span> Back to search
          </button>
        ) : (
          <button className="btn btn--dark nav-btn" onClick={openAdd}>
            <span className="nav-btn__plus" aria-hidden="true">+</span> Contribute a paper
          </button>
        )}
      </header>

      {!hasSearched && (
        <main className="home">
          <h1 className="home__title">
            Seventy-five thousand papers.<br />
            <em>One quiet search.</em>
          </h1>
          <p className="home__lede">
            An index of Computer Science research from arXiv, built from scratch with our own lexicon,
            inverted index and barrels. No database, just data structures.
          </p>

          <SearchBar value={query} onChange={setQuery} onSubmit={(q) => runSearch(q, 1)} loading={loading} />

          <p className="home__try">
            <span>Try</span>
            {EXAMPLES.map((ex, i) => (
              <span key={ex}>
                <button className="try-link" onClick={() => runSearch(ex, 1)}>{ex}</button>
                {i < EXAMPLES.length - 1 && <span className="sep">·</span>}
              </span>
            ))}
          </p>

          <dl className="stats">
            <div><dt>Papers indexed</dt><dd>{health ? <CountUp value={health.documents} /> : "—"}</dd></div>
            <div><dt>Distinct words</dt><dd>{health ? <CountUp value={health.words} /> : "—"}</dd></div>
            <div><dt>Barrels</dt><dd>{health ? <CountUp value={health.barrels} duration={900} /> : "—"}</dd></div>
            <div>
              <dt>Related concepts</dt>
              <dd className={health?.semantic ? "stats__on" : "stats__off"}>{health ? (health.semantic ? "On" : "Off") : "—"}</dd>
            </div>
          </dl>

          <Shelf onBrowse={browse} />
        </main>
      )}

      {view === "add" && <AddDocument onSearch={(q) => runSearch(q, 1)} />}

      {view === "search" && hasSearched && (
        <div className="reading-room">
          <Filters filters={filters} onChange={changeFilters} />
          <main className="results">
            {error && <div className="notice notice--error">The catalogue could not be reached: {error}. Is the backend running on port 8000?</div>}
            {data && !loading && (
              <div className="results__head">
                <p className="results__count">
                  <strong>{data.total.toLocaleString()}</strong> {data.total === 1 ? "paper" : "papers"} for <em>“{data.query}”</em>
                </p>
                <p className="results__meta">
                  found in <span className="mono">{data.took_ms} ms</span>
                  {data.total_pages > 1 && <> · page {data.page} of {data.total_pages.toLocaleString()}</>}
                </p>
              </div>
            )}
            {data?.unknown_terms?.length > 0 && !loading && (
              <p className="notice">Not in the index: <em>{data.unknown_terms.join(", ")}</em></p>
            )}
            {data?.expanded_terms?.length > 0 && !loading && (
              <p className="expanded">
                <span>Also searched related concepts</span>
                {data.expanded_terms.map((t) => <mark key={t} className="hl hl--semantic">{t}</mark>)}
              </p>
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
                onOpen={() => setViewing(i)}
              />
            ))}
            {!loading && data && data.total === 0 && (
              <div className="empty">
                <p className="empty__mark">∅</p>
                <h3>Nothing on these shelves</h3>
                <p>Try fewer words, turn on <strong>Related concepts</strong>, or clear the filters.</p>
              </div>
            )}
            {!loading && data && (
              <Pagination page={data.page} totalPages={data.total_pages} onChange={(p) => runSearch(data.query, p)} />
            )}
          </main>
        </div>
      )}

      <footer className="colophon">
        <span>Indexed with a custom lexicon, inverted index &amp; barrels</span>
        <span>Paper metadata courtesy of arXiv (CC0)</span>
      </footer>

      {viewing !== null && data?.results?.[viewing] && (
        <PaperModal
          results={data.results}
          index={viewing}
          terms={data.terms || []}
          expanded={data.expanded_terms || []}
          onClose={() => setViewing(null)}
          onNavigate={setViewing}
          onToast={showToast}
        />
      )}

      <div className={`toast ${toast ? "toast--show" : ""}`} role="status">{toast}</div>
    </div>
  );
}
