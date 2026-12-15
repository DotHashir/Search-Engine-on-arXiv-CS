import { useState } from "react";
import Highlight from "./Highlight.jsx";
import PaperThumb from "./PaperThumb.jsx";
import { CATEGORIES } from "../categories.js";
import { citation } from "../cite.js";

const BY_CODE = Object.fromEntries(CATEGORIES.map((c) => [c.code, c]));

// One search result: a thumbnail of the paper's first page next to its details.
// Clicking the thumbnail or "Preview" opens the full paper viewer.
export default function ResultCard({ result, rank, maxScore, index, terms, expanded, onOpen }) {
  const [copied, setCopied] = useState(false);
  const subject = BY_CODE[result.categories.find((c) => BY_CODE[c])] || null;
  const relevance = maxScore > 0 ? Math.max(8, Math.round((result.score / maxScore) * 100)) : 0;
  const authors = result.authors.length > 150 ? result.authors.slice(0, 150) + "…" : result.authors;

  const cite = async () => {
    try {
      await navigator.clipboard.writeText(citation(result));
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {
      /* clipboard blocked: nothing to do */
    }
  };

  return (
    <article className="result" style={{ animationDelay: `${index * 55}ms` }}>
      <PaperThumb result={result} onOpen={onOpen} />

      <div className="result__body">
        <div className="result__meta">
          <span className="result__rank">#{rank}</span>
          {subject && (
            <span className="result__subject" style={{ "--cloth": subject.cloth }}>{subject.name}</span>
          )}
          {result.year && <span>{result.year}</span>}
          <span className="result__id">{result.url ? `arXiv:${result.arxiv_id}` : result.arxiv_id}</span>
          {(result.doi || result.journal_ref) && <span className="badge badge--pub">Published</span>}
          {!result.url && <span className="badge badge--new">Added here</span>}
        </div>

        <h2 className="result__title">
          <button onClick={onOpen}><Highlight text={result.title} terms={terms} expanded={expanded} /></button>
        </h2>
        {authors && <p className="result__authors">{authors}</p>}
        <p className="result__snippet"><Highlight text={result.abstract_snippet} terms={terms} expanded={expanded} /></p>

        <div className="result__foot">
          <button className="btn btn--soft btn--sm" onClick={onOpen}>
            <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5 2h7l4 4v12H5z" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" /><path d="M12 2v4h4M8 10h5M8 13h5" stroke="currentColor" strokeWidth="1.6" fill="none" /></svg>
            Preview paper
          </button>
          {result.url && (
            <a className="btn btn--ghost btn--sm" href={result.url} target="_blank" rel="noreferrer">
              arXiv <span className="btn__arrow">↗</span>
            </a>
          )}
          <button className={`btn btn--ghost btn--sm ${copied ? "btn--done" : ""}`} onClick={cite}>
            {copied ? "Copied ✓" : <>Cite <span className="btn__arrow">❝</span></>}
          </button>
          <span className="meter" title={`Relevance score ${result.score}`}>
            <span className="meter__label">Relevance</span>
            <span className="meter__bar"><span style={{ width: `${relevance}%` }} /></span>
          </span>
        </div>
      </div>
    </article>
  );
}
