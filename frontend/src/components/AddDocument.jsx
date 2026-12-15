import { useEffect, useRef, useState } from "react";
import { addManual, getJobStatus, uploadFile } from "../api.js";
import PaperPage from "./PaperPage.jsx";

const TABS = [
  { id: "manual", label: "Write it", icon: "✎" },
  { id: "json", label: "JSON file", icon: "{ }" },
  { id: "text", label: "Text file", icon: "¶" },
];
const ACCEPT = { json: ".json,.jsonl", text: ".txt" };
const EMPTY_FORM = { title: "", abstract: "", authors: "", categories: "cs.IR" };
const SAMPLES = {
  json: `[
  {
    "id": "2512.00001",
    "title": "Efficient Tries for Query Autocompletion",
    "authors": "Ada Lovelace, Alan Turing",
    "abstract": "We present a compact trie that ...",
    "categories": "cs.DS cs.IR",
    "update_date": "2025-12-01"
  }
]`,
  text: `Efficient Tries for Query Autocompletion
We present a compact trie that stores the best
completions at every node, so suggestions are
returned in microseconds for any prefix ...`,
};

// Polls the background job until it is done or failed (indexing never blocks searches).
function useJob(jobId) {
  const [job, setJob] = useState(null);
  useEffect(() => {
    if (!jobId) { setJob(null); return undefined; }
    let stopped = false;
    const poll = async () => {
      try {
        const s = await getJobStatus(jobId);
        if (stopped) return;
        setJob(s);
        if (s.status === "queued" || s.status === "running") setTimeout(poll, 300);
      } catch (err) {
        if (!stopped) setJob({ status: "failed", error: err.message });
      }
    };
    poll();
    return () => { stopped = true; };
  }, [jobId]);
  return job;
}

function DropZone({ kind, file, setFile }) {
  const inputRef = useRef(null);
  const [over, setOver] = useState(false);
  return (
    <div
      className={`drop ${over ? "drop--over" : ""} ${file ? "drop--has" : ""}`}
      onClick={() => inputRef.current?.click()}
      onDragOver={(e) => { e.preventDefault(); setOver(true); }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); if (e.dataTransfer.files[0]) setFile(e.dataTransfer.files[0]); }}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && inputRef.current?.click()}
    >
      <input ref={inputRef} type="file" accept={ACCEPT[kind]} hidden onChange={(e) => setFile(e.target.files[0] || null)} />
      <span className="drop__file" aria-hidden="true"><span>{kind === "json" ? "JSON" : "TXT"}</span></span>
      {file ? (
        <p><strong>{file.name}</strong><br /><span className="muted">{(file.size / 1024).toFixed(1)} KB · click to change</span></p>
      ) : (
        <p><strong>Drop your file here</strong> or <u>browse</u><br /><span className="muted">{ACCEPT[kind]} · up to 20 MB</span></p>
      )}
    </div>
  );
}

function Steps({ job, ready }) {
  const status = job?.status;
  const stage = status === "done" ? 3 : status === "queued" || status === "running" ? 2 : ready ? 1 : 0;
  const steps = ["Describe the paper", "Cataloguing", "Searchable"];
  return (
    <ol className="steps">
      {steps.map((label, i) => {
        const n = i + 1;
        const state = status === "failed" && n === 2 ? "failed" : stage > n || (stage === 3 && n === 3) ? "done" : stage === n ? "active" : "";
        return (
          <li key={label} className={`steps__item steps__item--${state || "todo"}`}>
            <span className="steps__dot">{state === "done" ? "✓" : state === "failed" ? "!" : n}</span>
            <span>{label}</span>
          </li>
        );
      })}
    </ol>
  );
}

export default function AddDocument({ onSearch }) {
  const [tab, setTab] = useState("manual");
  const [form, setForm] = useState(EMPTY_FORM);
  const [file, setFile] = useState(null);
  const [jobId, setJobId] = useState(null);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const job = useJob(jobId);

  const abstractWords = form.abstract.trim() ? form.abstract.trim().split(/\s+/).length : 0;
  const manualValid = form.title.trim() && abstractWords >= 10;
  const ready = tab === "manual" ? manualValid : !!file;
  const running = job && (job.status === "queued" || job.status === "running");
  const done = job?.status === "done";
  const tabIndex = TABS.findIndex((t) => t.id === tab);

  const switchTab = (id) => { setTab(id); setFile(null); setError(""); setJobId(null); };
  const set = (key) => (e) => { setForm({ ...form, [key]: e.target.value }); if (done) setJobId(null); };

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    setJobId(null);
    setSubmitting(true);
    try {
      const res = tab === "manual" ? await addManual(form) : await uploadFile(tab, file);
      setJobId(res.job_id);
    } catch (err) {
      setError(err.message);
    } finally {
      setSubmitting(false);
    }
  };

  const reset = () => { setForm(EMPTY_FORM); setFile(null); setJobId(null); setError(""); };
  const cats = form.categories.split(/[\s,]+/).filter(Boolean);

  return (
    <main className="contribute">
      <section className="contribute__form">
        <h1 className="contribute__title">Add a paper to the library</h1>
        <p className="contribute__lede">
          It is catalogued in the background, in well under a minute, and can be searched the moment it is done.
          Searching keeps working while it happens.
        </p>

        <Steps job={job} ready={ready} />

        <div className="segmented" role="tablist" style={{ "--i": tabIndex }}>
          <span className="segmented__pill" aria-hidden="true" />
          {TABS.map((t) => (
            <button key={t.id} role="tab" aria-selected={tab === t.id}
                    className={`segmented__tab ${tab === t.id ? "is-active" : ""}`} onClick={() => switchTab(t.id)}>
              <span className="segmented__icon">{t.icon}</span>{t.label}
            </button>
          ))}
        </div>

        <form className="sheet" onSubmit={submit}>
          {tab === "manual" ? (
            <>
              <label className="field">
                <span className="field__label">Title</span>
                <input value={form.title} onChange={set("title")} placeholder="Efficient Tries for Real-Time Query Autocompletion" maxLength={300} />
              </label>
              <label className="field">
                <span className="field__label">
                  Abstract
                  <span className={`field__count ${abstractWords >= 10 ? "ok" : ""}`}>
                    {abstractWords >= 10 ? `✓ ${abstractWords} words` : `${abstractWords} / 10 words minimum`}
                  </span>
                </span>
                <textarea rows={6} value={form.abstract} onChange={set("abstract")} placeholder="Write or paste the abstract…" />
              </label>
              <div className="field-row">
                <label className="field">
                  <span className="field__label">Authors</span>
                  <input value={form.authors} onChange={set("authors")} placeholder="Ada Lovelace, Alan Turing" />
                </label>
                <label className="field">
                  <span className="field__label">Categories</span>
                  <input value={form.categories} onChange={set("categories")} placeholder="cs.IR cs.DS" />
                </label>
              </div>
            </>
          ) : (
            <DropZone kind={tab} file={file} setFile={setFile} />
          )}

          {error && <div className="notice notice--error">{error}</div>}
          {job?.status === "failed" && <div className="notice notice--error">Could not catalogue it: {job.error}</div>}

          <div className="sheet__actions">
            <button type="button" className="btn btn--ghost" onClick={reset}>Clear</button>
            <button type="submit" className="btn btn--primary btn--lg" disabled={!ready || submitting || running}>
              {submitting || running ? <><span className="spinner" /> Cataloguing…</> : <>Add to the library <span className="btn__arrow">→</span></>}
            </button>
          </div>
        </form>
      </section>

      <section className="contribute__preview" aria-label="Preview">
        <p className="preview__label">
          {tab === "manual" ? "Live preview · how it will appear in the library" : `Expected format · ${tab === "json" ? ".json / .jsonl" : ".txt"}`}
        </p>
        {tab === "manual" ? (
          <div className={`preview__page ${done ? "preview__page--done" : ""}`}>
            <PaperPage
              title={form.title}
              authors={form.authors}
              abstract={form.abstract}
              year={new Date().getFullYear()}
              categories={cats}
              arxivId={done ? "new paper" : ""}
              placeholder={!form.title && !form.abstract}
            >
              {done && <div className="stamp" aria-hidden="true">Indexed<small>{new Date().toLocaleDateString()}</small></div>}
            </PaperPage>
          </div>
        ) : (
          <pre className="sample"><code>{SAMPLES[tab]}</code></pre>
        )}

        {done && (
          <div className="done-card">
            <p>
              <strong>{job.doc_ids?.length || 0}</strong> paper{job.doc_ids?.length === 1 ? "" : "s"} added
              {job.skipped_duplicates ? `, ${job.skipped_duplicates} duplicate(s) skipped` : ""} in{" "}
              <strong>{Math.round(job.took_ms)} ms</strong>.
            </p>
            {tab === "manual" && form.title && (
              <button className="btn btn--dark btn--sm" onClick={() => onSearch(form.title)}>
                Find it in the library <span className="btn__arrow">→</span>
              </button>
            )}
          </div>
        )}
      </section>
    </main>
  );
}
