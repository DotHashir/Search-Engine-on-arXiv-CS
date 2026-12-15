import { useEffect, useRef, useState } from "react";
import { addManual, getJobStatus, uploadFile } from "../api.js";

const TABS = [
  { id: "manual", label: "✍️ Manual entry" },
  { id: "json", label: "🗂️ JSON file" },
  { id: "text", label: "📄 Text file" },
];
const ACCEPT = { json: ".json,.jsonl", text: ".txt" };
const HELP = {
  json: "A .json array / object or .jsonl file in the arXiv dataset format (id, title, abstract, authors, categories, …).",
  text: "A .txt file: the first line is the title, everything after it is the abstract.",
};
const EMPTY_FORM = { title: "", abstract: "", authors: "", categories: "cs.IR" };

// Polls the background job until it is done or failed (indexing never blocks searches).
function useJob(jobId) {
  const [job, setJob] = useState(null);
  useEffect(() => {
    if (!jobId) return undefined;
    let stopped = false;
    const t0 = performance.now();
    const poll = async () => {
      try {
        const s = await getJobStatus(jobId);
        if (stopped) return;
        setJob({ ...s, elapsed: Math.round(performance.now() - t0) });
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
      <div className="drop__icon">{file ? "✅" : "⬆️"}</div>
      {file ? (
        <p><strong>{file.name}</strong> · {(file.size / 1024).toFixed(1)} KB<br /><span className="muted">Click to choose another file</span></p>
      ) : (
        <p><strong>Drop your file here</strong> or click to browse<br /><span className="muted">{ACCEPT[kind]} · max 20 MB</span></p>
      )}
    </div>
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
  const canSubmit = !submitting && (tab === "manual" ? manualValid : !!file);

  const switchTab = (id) => { setTab(id); setFile(null); setError(""); setJobId(null); };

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
  const running = job && (job.status === "queued" || job.status === "running");

  return (
    <main className="add">
      <div className="add__head">
        <h2>Add papers to the index</h2>
        <p className="muted">New papers are indexed in the background in well under a minute and become searchable immediately. Searching keeps working while they are added.</p>
      </div>

      <div className="tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t.id} role="tab" aria-selected={tab === t.id}
                  className={`tabs__tab ${tab === t.id ? "tabs__tab--active" : ""}`} onClick={() => switchTab(t.id)}>
            {t.label}
          </button>
        ))}
      </div>

      <form className="panel" onSubmit={submit}>
        {tab === "manual" ? (
          <>
            <label className="field">
              <span>Title *</span>
              <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })}
                     placeholder="e.g. Efficient Tries for Real-Time Query Autocompletion" maxLength={300} />
            </label>
            <label className="field">
              <span>Abstract * <em className={abstractWords >= 10 ? "ok" : ""}>{abstractWords} words (min 10)</em></span>
              <textarea rows={6} value={form.abstract} onChange={(e) => setForm({ ...form, abstract: e.target.value })}
                        placeholder="Paste or write the abstract…" />
            </label>
            <div className="field-row">
              <label className="field">
                <span>Authors</span>
                <input value={form.authors} onChange={(e) => setForm({ ...form, authors: e.target.value })} placeholder="Ada Lovelace, Alan Turing" />
              </label>
              <label className="field">
                <span>Categories</span>
                <input value={form.categories} onChange={(e) => setForm({ ...form, categories: e.target.value })} placeholder="cs.IR cs.DS" />
              </label>
            </div>
          </>
        ) : (
          <>
            <p className="muted">{HELP[tab]}</p>
            <DropZone kind={tab} file={file} setFile={setFile} />
          </>
        )}

        {error && <div className="alert">⚠️ {error}</div>}

        <div className="panel__actions">
          <button type="button" className="btn-ghost" onClick={reset}>Reset</button>
          <button type="submit" className="btn-primary" disabled={!canSubmit || running}>
            {submitting || running ? <span className="spinner" /> : "Add to index"}
          </button>
        </div>
      </form>

      {job && (
        <div className={`job job--${job.status}`} aria-live="polite">
          <div className="job__bar"><span /></div>
          {running && <p>⏳ Indexing… <span className="muted">({job.status})</span></p>}
          {job.status === "done" && (
            <>
              <p>
                🎉 Added <strong>{job.doc_ids?.length || 0}</strong> paper{job.doc_ids?.length === 1 ? "" : "s"}
                {job.skipped_duplicates ? `, skipped ${job.skipped_duplicates} duplicate(s)` : ""} in{" "}
                <strong>{Math.round(job.took_ms ?? job.elapsed)} ms</strong>.
              </p>
              {tab === "manual" && form.title && (
                <button className="chip" onClick={() => onSearch(form.title)}>🔍 Search for it now</button>
              )}
            </>
          )}
          {job.status === "failed" && <p>❌ Failed: {job.error}</p>}
        </div>
      )}
    </main>
  );
}
