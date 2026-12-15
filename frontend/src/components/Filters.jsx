import { CATEGORIES } from "../categories.js";

const YEARS = Array.from({ length: 2026 - 2010 + 1 }, (_, i) => 2010 + i);

// "Refine" sidebar: semantic switch, category list and year range. Any change re-runs the search.
export default function Filters({ filters, onChange }) {
  const set = (key, value) => onChange({ ...filters, [key]: value });
  const active = filters.category || filters.yearFrom || filters.yearTo;

  return (
    <aside className="refine" aria-label="Refine results">
      <h3 className="refine__title">Refine</h3>

      <label className={`switch ${filters.semantic ? "switch--on" : ""}`}>
        <input type="checkbox" checked={filters.semantic} onChange={(e) => set("semantic", e.target.checked)} />
        <span className="switch__track"><span className="switch__thumb" /></span>
        <span className="switch__text">
          <strong>Related concepts</strong>
          <small>also match synonyms, e.g. car → vehicle</small>
        </span>
      </label>

      <div className="refine__group">
        <span className="refine__label">Published between</span>
        <div className="refine__years">
          <select value={filters.yearFrom} onChange={(e) => set("yearFrom", e.target.value)} aria-label="From year">
            <option value="">any</option>
            {YEARS.map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
          <span>–</span>
          <select value={filters.yearTo} onChange={(e) => set("yearTo", e.target.value)} aria-label="To year">
            <option value="">any</option>
            {YEARS.map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
        </div>
      </div>

      <div className="refine__group">
        <span className="refine__label">Subject</span>
        <ul className="refine__cats">
          <li>
            <button className={!filters.category ? "is-active" : ""} onClick={() => set("category", "")}>
              All subjects
            </button>
          </li>
          {CATEGORIES.map((c) => (
            <li key={c.code}>
              <button className={filters.category === c.code ? "is-active" : ""} onClick={() => set("category", c.code)}>
                <i style={{ background: c.cloth }} />
                {c.name}
                <code>{c.code}</code>
              </button>
            </li>
          ))}
        </ul>
      </div>

      {active && (
        <button className="refine__clear" onClick={() => onChange({ ...filters, category: "", yearFrom: "", yearTo: "" })}>
          Clear filters
        </button>
      )}
    </aside>
  );
}
