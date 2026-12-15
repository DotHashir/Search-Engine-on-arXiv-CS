// One search result: title links to arXiv, with year, categories, authors, snippet and a relevance bar.
export default function ResultCard({ result, rank, maxScore, index }) {
  const relevance = maxScore > 0 ? Math.max(6, Math.round((result.score / maxScore) * 100)) : 0;
  const authors = result.authors.length > 140 ? result.authors.slice(0, 140) + "…" : result.authors;

  return (
    <article className="card" style={{ animationDelay: `${index * 45}ms` }}>
      <div className="card__rank">#{rank}</div>
      <div className="card__body">
        <a className="card__title" href={result.url} target="_blank" rel="noreferrer">
          {result.title}
        </a>
        <div className="card__meta">
          {result.year && <span className="pill pill--year">{result.year}</span>}
          {result.categories.slice(0, 4).map((c) => (
            <span key={c} className="pill">{c}</span>
          ))}
          {(result.doi || result.journal_ref) && <span className="pill pill--pub">Published</span>}
          <span className="card__id">arXiv:{result.arxiv_id}</span>
        </div>
        {authors && <p className="card__authors">{authors}</p>}
        <p className="card__snippet">{result.abstract_snippet}</p>
        <div className="card__score" title={`Score ${result.score}`}>
          <div className="card__score-bar" style={{ width: `${relevance}%` }} />
        </div>
      </div>
    </article>
  );
}
