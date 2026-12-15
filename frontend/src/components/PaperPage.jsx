import Highlight from "./Highlight.jsx";

// The first page of a paper, typeset like a LaTeX article on arXiv: the grey arXiv stamp in the
// left margin, centred title, authors, date, an "Abstract" heading and a justified abstract.
// Used full-size in the paper viewer, as a live preview on the contribute page, and scaled
// down as the thumbnail next to every search result.
export default function PaperPage({
  title, authors, abstract, year, categories = [], arxivId, doi, journalRef,
  terms = [], expanded = [], placeholder = false, children,
}) {
  const primary = categories[0] || "cs";
  const stamp = arxivId ? `${/^\d|\//.test(arxivId) ? "arXiv:" : ""}${arxivId}  [${primary}]  ${year ?? ""}` : "";
  const hl = (text) => <Highlight text={text} terms={terms} expanded={expanded} />;

  return (
    <div className={`paper-page ${placeholder ? "paper-page--placeholder" : ""}`}>
      {stamp && <div className="paper-page__stamp">{stamp}</div>}
      <h1 className="paper-page__title">{title ? hl(title) : "Your paper’s title"}</h1>
      <p className="paper-page__authors">{authors || "Author names"}</p>
      <p className="paper-page__date">{year ?? new Date().getFullYear()}</p>
      <h2 className="paper-page__abstract-h">Abstract</h2>
      <p className="paper-page__abstract">{abstract ? hl(abstract) : "The abstract appears here as you write it…"}</p>
      {categories.length > 0 && (
        <p className="paper-page__subjects"><em>Subjects:</em> {categories.join(", ")}</p>
      )}
      {(journalRef || doi) && (
        <p className="paper-page__footnote">
          {journalRef && <>Published in <em>{journalRef}</em>. </>}
          {doi && <>DOI: {doi}</>}
        </p>
      )}
      <span className="paper-page__folio">1</span>
      {children}
    </div>
  );
}
