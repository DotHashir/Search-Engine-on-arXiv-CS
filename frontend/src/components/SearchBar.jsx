import { useEffect, useRef, useState } from "react";
import { autocomplete } from "../api.js";

const DEBOUNCE_MS = 60;

// Splits "graph neu" into ["graph ", "neu"]: only the word being typed is completed.
function splitLastWord(text) {
  const m = text.match(/^(.*?)(\S*)$/s);
  return m ? [m[1], m[2]] : ["", text];
}

// Big search input with a real-time autocomplete dropdown (Trie on the backend, < 100 ms).
// Keys: ↑/↓ move, Enter/Tab accept, Esc closes. Press "/" anywhere to focus.
export default function SearchBar({ value, onChange, onSubmit, loading, compact }) {
  const inputRef = useRef(null);
  const abortRef = useRef(null);
  const [suggestions, setSuggestions] = useState([]);
  const [active, setActive] = useState(-1);
  const [open, setOpen] = useState(false);
  const [latency, setLatency] = useState(null);

  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== "/" || document.activeElement === inputRef.current) return;
      const el = document.activeElement;
      const tag = el?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el?.isContentEditable) return;
      e.preventDefault();
      inputRef.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Fetch suggestions for the last word, debounced; stale requests are aborted.
  useEffect(() => {
    const [, word] = splitLastWord(value);
    if (word.length < 1 || /\s$/.test(value)) {
      setSuggestions([]);
      return;
    }
    const timer = setTimeout(async () => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const t0 = performance.now();
      try {
        const res = await autocomplete(word, controller.signal);
        setSuggestions(res.suggestions || []);
        setLatency(Math.round(performance.now() - t0));
        setActive(-1);
      } catch (err) {
        if (err.name !== "AbortError") setSuggestions([]);
      }
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [value]);

  const accept = (word, submit = false) => {
    const [before] = splitLastWord(value);
    const next = `${before}${word}`;
    onChange(submit ? next : `${next} `);
    setSuggestions([]);
    setOpen(false);
    if (submit) onSubmit(next.trim());
    inputRef.current?.focus();
  };

  const onKeyDown = (e) => {
    if (!open || suggestions.length === 0) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((i) => (i + 1) % suggestions.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((i) => (i <= 0 ? suggestions.length - 1 : i - 1));
    } else if (e.key === "Tab" && suggestions.length) {
      e.preventDefault();
      accept(suggestions[Math.max(active, 0)]);
    } else if (e.key === "Enter" && active >= 0) {
      e.preventDefault();
      accept(suggestions[active], true);
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  };

  const submit = (e) => {
    e.preventDefault();
    setOpen(false);
    if (value.trim()) onSubmit(value.trim());
  };

  const [, typed] = splitLastWord(value);
  const showDropdown = open && suggestions.length > 0;

  return (
    <form className={`searchbar ${compact ? "searchbar--compact" : ""} ${showDropdown ? "searchbar--open" : ""}`}
          onSubmit={submit} role="search">
      <svg className="searchbar__icon" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" strokeWidth="2" />
        <path d="M20 20l-4-4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      </svg>
      <input
        ref={inputRef}
        className="searchbar__input"
        type="text"
        value={value}
        onChange={(e) => { onChange(e.target.value); setOpen(true); }}
        onFocus={() => suggestions.length && value && setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 120)}
        onKeyDown={onKeyDown}
        placeholder="Search titles, abstracts and authors…"
        aria-label="Search papers"
        aria-autocomplete="list"
        aria-expanded={showDropdown}
        aria-controls="autocomplete-list"
        autoComplete="off"
        spellCheck="false"
        autoFocus
      />
      {!value && <kbd className="searchbar__hint">/</kbd>}
      <button className="btn btn--primary searchbar__btn" type="submit" disabled={loading || !value.trim()}>
        {loading ? <span className="spinner" aria-label="Searching" /> : <>Search <span className="btn__arrow" aria-hidden="true">→</span></>}
      </button>

      {showDropdown && (
        <ul className="ac" id="autocomplete-list" role="listbox">
          {suggestions.map((s, i) => (
            <li
              key={s}
              role="option"
              aria-selected={i === active}
              className={`ac__item ${i === active ? "ac__item--active" : ""}`}
              onMouseDown={(e) => { e.preventDefault(); accept(s, true); }}
              onMouseEnter={() => setActive(i)}
            >
              <svg className="ac__icon" viewBox="0 0 24 24" aria-hidden="true">
                <circle cx="11" cy="11" r="6" fill="none" stroke="currentColor" strokeWidth="2" />
                <path d="M19 19l-3.5-3.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
              </svg>
              <span>
                <strong>{s.slice(0, typed.length)}</strong>{s.slice(typed.length)}
              </span>
              {i === active && <kbd className="ac__kbd">Tab</kbd>}
            </li>
          ))}
          {latency !== null && (
            <li className="ac__footer" aria-hidden="true">
              <span>↑↓ navigate · Tab complete · Enter search</span>
              <span className="ac__latency">⚡ {latency} ms</span>
            </li>
          )}
        </ul>
      )}
    </form>
  );
}
