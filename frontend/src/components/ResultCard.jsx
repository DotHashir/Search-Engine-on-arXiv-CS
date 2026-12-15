import Highlight from "./Highlight.jsx";

// One search result: title links to arXiv, with year, categories, authors, highlighted snippet and a relevance bar.
export default function ResultCard({ result, rank, maxScore, index, terms, expanded }) {
  const relevance = maxScore > 0 ? Math.max(6, Math.round((result.score / maxScore) * 100)) : 0;
  const authors = result.authors.length > 140 ? result.authors.slice(0, 140) + "…" : result.authors;
  const Title = result.url ? "a" : "span";

  return (
    <article className="card" style={{ animationDelay: `${index * 45}ms` }}>
      <div className="card__rank">#{rank}</div>
      <div className="card__body">
        <Title className="card__title" {...(result.url ? { href: result.url, target: "_blank", rel: "noreferrer" } : {})}>
          <Highlight text={result.title} terms={terms} expanded={expanded} />
        </Title>
        <div className="card__meta">
          {result.year && <span className="pill pill--year">{result.year}</span>}
          {result.categories.slice(0, 4).map((c) => (
            <span key={c} className="pill">{c}</span>
          ))}
          {(result.doi || result.journal_ref) && <span className="pill pill--pub">Published</span>}
          {!result.url && <span className="pill pill--new">Added by user</span>}
          <span className="card__id">{result.url ? `arXiv:${result.arxiv_id}` : result.arxiv_id}</span>
        </div>
        {authors && <p className="card__authors">{authors}</p>}
        <p className="card__snippet">
          <Highlight text={result.abstract_snippet} terms={terms} expanded={expanded} />
        </p>
        <div className="card__score" title={`Relevance score ${result.score}`}>
          <div className="card__score-bar" style={{ width: `${relevance}%` }} />
        </div>
      </div>
    </article>
  );
}
