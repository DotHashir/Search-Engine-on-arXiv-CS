import { useEffect, useRef } from "react";

// Big search input. Press "/" anywhere on the page to focus it.
export default function SearchBar({ value, onChange, onSubmit, loading, compact }) {
  const inputRef = useRef(null);

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "/" && document.activeElement !== inputRef.current) {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const submit = (e) => {
    e.preventDefault();
    if (value.trim()) onSubmit(value.trim());
  };

  return (
    <form className={`searchbar ${compact ? "searchbar--compact" : ""}`} onSubmit={submit} role="search">
      <svg className="searchbar__icon" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" strokeWidth="2" />
        <path d="M20 20l-4-4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      </svg>
      <input
        ref={inputRef}
        className="searchbar__input"
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder="Search 75,000 CS papers… e.g. graph neural networks"
        aria-label="Search papers"
        autoComplete="off"
        spellCheck="false"
        autoFocus
      />
      {!value && <kbd className="searchbar__hint">/</kbd>}
      <button className="searchbar__btn" type="submit" disabled={loading || !value.trim()}>
        {loading ? <span className="spinner" aria-label="Searching" /> : "Search"}
      </button>
    </form>
  );
}
