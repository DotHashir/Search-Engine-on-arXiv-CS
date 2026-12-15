const CATEGORIES = [
  ["", "All categories"], ["cs.AI", "Artificial Intelligence"], ["cs.CL", "Computation & Language"],
  ["cs.CR", "Cryptography & Security"], ["cs.CV", "Computer Vision"], ["cs.DB", "Databases"],
  ["cs.DC", "Distributed Computing"], ["cs.DS", "Data Structures & Algorithms"], ["cs.GT", "Game Theory"],
  ["cs.HC", "Human-Computer Interaction"], ["cs.IR", "Information Retrieval"], ["cs.IT", "Information Theory"],
  ["cs.LG", "Machine Learning"], ["cs.LO", "Logic"], ["cs.NE", "Neural & Evolutionary"],
  ["cs.NI", "Networking"], ["cs.PL", "Programming Languages"], ["cs.RO", "Robotics"],
  ["cs.SE", "Software Engineering"], ["cs.SI", "Social Networks"], ["cs.SY", "Systems & Control"],
];
const YEARS = Array.from({ length: 2026 - 2010 + 1 }, (_, i) => 2010 + i);

// Semantic toggle + category and year-range filters. Any change re-runs the search from page 1.
export default function Filters({ filters, onChange }) {
  const set = (key, value) => onChange({ ...filters, [key]: value });
  return (
    <div className="filters">
      <label className={`toggle ${filters.semantic ? "toggle--on" : ""}`} title="Also match synonyms and related concepts (GloVe)">
        <input type="checkbox" checked={filters.semantic} onChange={(e) => set("semantic", e.target.checked)} />
        <span className="toggle__track"><span className="toggle__thumb" /></span>
        <span>✨ Semantic</span>
      </label>
      <select className="select" value={filters.category} onChange={(e) => set("category", e.target.value)} aria-label="Category">
        {CATEGORIES.map(([v, label]) => <option key={v} value={v}>{v ? `${v} · ${label}` : label}</option>)}
      </select>
      <select className="select" value={filters.yearFrom} onChange={(e) => set("yearFrom", e.target.value)} aria-label="From year">
        <option value="">From year</option>
        {YEARS.map((y) => <option key={y} value={y}>{y}</option>)}
      </select>
      <select className="select" value={filters.yearTo} onChange={(e) => set("yearTo", e.target.value)} aria-label="To year">
        <option value="">To year</option>
        {YEARS.map((y) => <option key={y} value={y}>{y}</option>)}
      </select>
      {(filters.category || filters.yearFrom || filters.yearTo) && (
        <button className="filters__clear" onClick={() => onChange({ ...filters, category: "", yearFrom: "", yearTo: "" })}>
          Clear filters
        </button>
      )}
    </div>
  );
}
