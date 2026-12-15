// Placeholder results shown while a search is running.
export default function Skeleton({ count = 4 }) {
  return Array.from({ length: count }, (_, i) => (
    <div key={i} className="result result--skeleton" aria-hidden="true">
      <span className="sk sk--thumb" />
      <div className="result__body">
        <div className="sk sk--line sk--short" />
        <div className="sk sk--title" />
        <div className="sk sk--line" />
        <div className="sk sk--line" />
      </div>
    </div>
  ));
}
