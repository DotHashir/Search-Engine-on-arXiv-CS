import { CATEGORIES } from "../categories.js";

// A bookshelf of arXiv categories. Each spine tilts out on hover; clicking it browses that category.
// Spine heights vary slightly (deterministic per category) so the shelf looks hand-stacked.
const heightFor = (code) => 150 + ((code.charCodeAt(3) * 7 + code.charCodeAt(4) * 13) % 46);

export default function Shelf({ onBrowse }) {
  return (
    <section className="shelf" aria-label="Browse by category">
      <div className="shelf__head">
        <span className="eyebrow">Browse the stacks</span>
        <span className="shelf__hint">Pick a volume to explore its papers</span>
      </div>
      <div className="shelf__books">
        {CATEGORIES.map((c, i) => (
          <button
            key={c.code}
            className="spine"
            style={{ "--cloth": c.cloth, "--h": `${heightFor(c.code)}px`, animationDelay: `${i * 35}ms` }}
            onClick={() => onBrowse(c)}
            title={`${c.name} (${c.code})`}
          >
            <span className="spine__band" />
            <span className="spine__title">{c.short}</span>
            <span className="spine__code">{c.code.replace("cs.", "")}</span>
          </button>
        ))}
      </div>
      <div className="shelf__plank" />
    </section>
  );
}
