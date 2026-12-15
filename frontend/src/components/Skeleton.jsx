// Placeholder cards shown while a search is running.
export default function Skeleton({ count = 4 }) {
  return Array.from({ length: count }, (_, i) => (
    <div key={i} className="card card--skeleton" aria-hidden="true">
      <div className="sk sk--title" />
      <div className="sk sk--line" />
      <div className="sk sk--line sk--short" />
    </div>
  ));
}
