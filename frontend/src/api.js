// Thin wrapper around the FastAPI backend (api/main.py).
// In development Vite proxies /api to http://127.0.0.1:8000; in production the backend serves this app.
const BASE = import.meta.env.VITE_API_BASE || "";

async function request(path, options = {}) {
  const res = await fetch(`${BASE}${path}`, options);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* response was not JSON */
    }
    throw new Error(detail);
  }
  return res.json();
}

export function searchPapers({ q, page = 1, pageSize = 10, semantic = false, yearFrom, yearTo, category, signal }) {
  const params = new URLSearchParams({ q, page, page_size: pageSize, semantic });
  if (yearFrom) params.set("year_from", yearFrom);
  if (yearTo) params.set("year_to", yearTo);
  if (category) params.set("category", category);
  return request(`/api/search?${params}`, { signal });
}

export function getHealth() {
  return request("/api/health");
}

export function autocomplete(prefix, signal) {
  return request(`/api/autocomplete?${new URLSearchParams({ prefix })}`, { signal });
}

export function getDocument(docId) {
  return request(`/api/document/${docId}`);
}

// Uploads a .json/.jsonl or .txt file; the backend indexes it in the background and returns a job_id.
export function uploadFile(kind, file) {
  const form = new FormData();
  form.append("file", file);
  return request(`/api/add/${kind}`, { method: "POST", body: form });
}

export function addManual(doc) {
  return request("/api/add/manual", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(doc),
  });
}

export function getJobStatus(jobId) {
  return request(`/api/add/status/${jobId}`);
}
