// Plain-text and BibTeX citations for a search result or document record.
export function citation(r) {
  const authors = r.authors || "Unknown author";
  const id = r.url ? `arXiv:${r.arxiv_id}` : r.arxiv_id;
  return `${authors} (${r.year ?? "n.d."}). ${r.title}. ${id}.${r.doi ? ` https://doi.org/${r.doi}` : ""}`;
}

export function bibtex(r) {
  const first = (r.authors || "anon").split(/,| and /)[0].trim().split(/\s+/).pop().toLowerCase().replace(/[^a-z]/g, "");
  const word = (r.title || "paper").toLowerCase().match(/[a-z]{4,}/)?.[0] || "paper";
  const lines = [
    `@article{${first}${r.year ?? ""}${word},`,
    `  title   = {${r.title}},`,
    `  author  = {${(r.authors || "").replace(/,\s*/g, " and ")}},`,
    `  year    = {${r.year ?? ""}},`,
  ];
  if (r.url) lines.push(`  eprint  = {${r.arxiv_id}},`, `  archivePrefix = {arXiv},`);
  if (r.doi) lines.push(`  doi     = {${r.doi}},`);
  lines.push("}");
  return lines.join("\n");
}
