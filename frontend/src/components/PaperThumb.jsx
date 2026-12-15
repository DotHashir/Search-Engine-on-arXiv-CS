import PaperPage from "./PaperPage.jsx";

// A real miniature of the paper's first page (the full page rendered and scaled down, like a PDF
// thumbnail). It tilts up on hover; clicking opens the paper viewer.
export default function PaperThumb({ result, onOpen }) {
  return (
    <button className="thumb" onClick={onOpen} aria-label={`Preview “${result.title}”`}>
      <span className="thumb__sheet">
        <PaperPage
          title={result.title}
          authors={result.authors}
          abstract={result.abstract_snippet.replace(/^…\s*/, "").replace(/\s*…$/, "")}
          year={result.year}
          categories={result.categories}
          arxivId={result.arxiv_id}
        />
      </span>
      <span className="thumb__hint">Preview</span>
    </button>
  );
}
