// Wraps words that match the query (or its semantic expansions) in <mark>.
// Matching is by word prefix after lowercasing, so "networks" is highlighted for the term "network".
const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

export default function Highlight({ text, terms = [], expanded = [] }) {
  if (!text) return null;
  const all = [...terms, ...expanded].filter((t) => t.length > 1);
  if (all.length === 0) return text;
  const re = new RegExp(`\\b(${all.map(escape).join("|")})[a-z]*`, "gi");
  const expandedSet = new Set(expanded.map((t) => t.toLowerCase()));
  const parts = [];
  let last = 0;
  for (const m of text.matchAll(re)) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    const isExpanded = expandedSet.has(m[1].toLowerCase());
    parts.push(
      <mark key={m.index} className={isExpanded ? "hl hl--semantic" : "hl"}>{m[0]}</mark>
    );
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}
