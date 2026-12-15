import { useEffect, useRef, useState } from "react";
import PaperPage from "./PaperPage.jsx";
import { getDocument } from "../api.js";
import { citation, bibtex } from "../cite.js";

// Full-screen paper viewer. Loads the complete record (full abstract) for the selected result.
// Keys: Esc closes, ← / → move to the previous / next result on the page.
export default function PaperModal({ results, index, terms, expanded, onClose, onNavigate, onToast }) {
  const result = results[index];
  const [doc, setDoc] = useState(null);
  const closeRef = useRef(null);

  useEffect(() => {
    let alive = true;
    setDoc(null);
    getDocument(result.doc_id)
      .then((d) => alive && setDoc(d))
      .catch(() => alive && setDoc({}));
    return () => { alive = false; };
  }, [result.doc_id]);

  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e) => {
      if (e.key === "Escape") onClose();
      if (e.key === "ArrowRight" && index < results.length - 1) onNavigate(index + 1);
      if (e.key === "ArrowLeft" && index > 0) onNavigate(index - 1);
    };
    window.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
    };
  }, [index, results.length, onClose, onNavigate]);

  const copy = async (text, label) => {
    try {
      await navigator.clipboard.writeText(text);
      onToast(`${label} copied to clipboard`);
    } catch {
      onToast("Your browser blocked the clipboard");
    }
  };

  const full = { ...result, ...(doc || {}) };
  const abstract = doc?.abstract || result.abstract_snippet;

  return (
    <div className="viewer" role="dialog" aria-modal="true" aria-label={result.title} onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="viewer__stage" key={result.doc_id}>
        <PaperPage
          title={full.title}
          authors={full.authors}
          abstract={abstract}
          year={full.year}
          categories={full.categories}
          arxivId={full.arxiv_id}
          doi={full.doi}
          journalRef={full.journal_ref}
          terms={terms}
          expanded={expanded}
        >
          {!doc && <span className="viewer__loading">Fetching the full record…</span>}
        </PaperPage>
      </div>

      <aside className="viewer__side">
        <button ref={closeRef} className="btn btn--ghost btn--icon viewer__close" onClick={onClose} aria-label="Close (Esc)">✕</button>
        <p className="viewer__count">Result {index + 1} of {results.length}</p>
        <div className="viewer__actions">
          {full.url && (
            <a className="btn btn--primary" href={full.url} target="_blank" rel="noreferrer">
              Read on arXiv <span className="btn__arrow">↗</span>
            </a>
          )}
          {full.url && (
            <a className="btn btn--soft" href={full.url.replace("/abs/", "/pdf/")} target="_blank" rel="noreferrer">
              Download PDF <span className="btn__arrow">↓</span>
            </a>
          )}
          <button className="btn btn--soft" onClick={() => copy(citation(full), "Citation")}>Copy citation <span className="btn__arrow">❝</span></button>
          <button className="btn btn--soft" onClick={() => copy(bibtex(full), "BibTeX")}>Copy BibTeX <span className="btn__arrow">{"{}"}</span></button>
        </div>
        <div className="viewer__nav">
          <button className="btn btn--ghost" disabled={index === 0} onClick={() => onNavigate(index - 1)}>← Previous</button>
          <button className="btn btn--ghost" disabled={index === results.length - 1} onClick={() => onNavigate(index + 1)}>Next →</button>
        </div>
        <p className="viewer__keys"><kbd>←</kbd> <kbd>→</kbd> browse · <kbd>Esc</kbd> close</p>
      </aside>
    </div>
  );
}
