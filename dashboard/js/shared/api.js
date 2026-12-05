import { ensureDevToken } from './dev-auth.js';

// ── Shared API client ─────────────────────────────────────────────────────────
// api()      → throws on error — use for writes/actions
// apiFetch() → returns null on error — use for reads

export const apiBase = () => (window.RITA_API_BASE || '').replace(/\/$/, '');

// Each api() call sends its own X-Request-ID. A thrown Error carries `status` and `traceId`
// (message unchanged); a page can show "(ref <first 8 chars>)" and the Ops dashboard
// (Observability → Error log) finds the server traceback by that ref.
function _newRequestId() {
  try { const c = globalThis.crypto; if (c && c.randomUUID) return c.randomUUID(); } catch (e) { /* fall through */ }
  return 'r' + Date.now().toString(16) + Math.random().toString(16).slice(2, 10);
}

function _httpError(r, err, requestId) {
  const hdr = r.headers && typeof r.headers.get === 'function' ? r.headers.get('X-Request-ID') : null;
  const traceId = (err && err.trace_id) || hdr || requestId;
  const e = new Error(_detailText(err && err.detail, r.statusText));
  e.status = r.status;
  e.traceId = traceId;
  return e;
}

export async function api(path, method = 'GET', body = null, _retried = false) {
  const token = sessionStorage.getItem('auth_token');
  const requestId = _newRequestId();
  const opts = { method, headers: { 'Content-Type': 'application/json', 'X-Request-ID': requestId, ...(token ? { 'Authorization': `Bearer ${token}` } : {}) } };
  if (body) opts.body = JSON.stringify(body);
  const r = await fetch(apiBase() + path, opts);
  if (!r.ok) {
    if (r.status === 401) {
      sessionStorage.removeItem('auth_token');
      // Localhost: a stale/expired dev token is re-minted transparently (once), as boot does.
      if (!_retried && await ensureDevToken(true)) return api(path, method, body, true);
      const _isLocal = ['localhost', '127.0.0.1', '0.0.0.0'].includes(location.hostname);
      if (!_isLocal) {
        sessionStorage.setItem('post_login_redirect', window.location.href);
        window.location.href = '/auth/google/login';
        return;
      }
      throw new Error('Session expired — please log in again');
    }
    const err = await r.json().catch(() => ({ detail: r.statusText }));
    throw _httpError(r, err, requestId);
  }
  return r.json();
}

// FastAPI `detail` is a string, or (422) a list of {loc, msg} — flatten to readable text.
function _detailText(detail, fallback) {
  if (Array.isArray(detail)) {
    return detail.map(d => (d && d.msg) ? `${(d.loc || []).slice(1).join('.')} ${d.msg}`.trim() : String(d)).join('; ');
  }
  return detail ? String(detail) : fallback;
}

// apiUpload() → multipart POST (FormData). No Content-Type header: the browser adds the boundary.
// Mirrors api()'s 401 handling and throws Error(message) with a readable FastAPI `detail`.
export async function apiUpload(path, formData, method = 'POST', _retried = false) {
  const token = sessionStorage.getItem('auth_token');
  const r = await fetch(apiBase() + path, {
    method, body: formData, headers: token ? { 'Authorization': `Bearer ${token}` } : {},
  });
  if (!r.ok) {
    if (r.status === 401) {
      sessionStorage.removeItem('auth_token');
      // Localhost: a stale/expired dev token is re-minted transparently (once), as boot does.
      if (!_retried && await ensureDevToken(true)) return apiUpload(path, formData, method, true);
      const _isLocal = ['localhost', '127.0.0.1', '0.0.0.0'].includes(location.hostname);
      if (!_isLocal) {
        sessionStorage.setItem('post_login_redirect', window.location.href);
        window.location.href = '/auth/google/login';
        return;
      }
      throw new Error('Session expired — please log in again');
    }
    const err = await r.json().catch(() => ({ detail: r.statusText }));
    throw new Error(_detailText(err.detail, r.statusText));
  }
  return r.json();
}

export async function apiFetch(url, options = {}) {
  const traceId = window.SESSION_TRACE_ID || Math.random().toString(16).slice(2);
  try {
    const r = await fetch(apiBase() + url, {
      ...options,
      headers: { 'X-Request-ID': traceId, ...(options.headers || {}) },
    });
    if (!r.ok) { console.warn(`[api] ${url} → ${r.status}`, traceId); return null; }
    return await r.json();
  } catch (e) {
    console.warn(`[api] ${url} fetch error`, e, traceId);
    return null;
  }
}
