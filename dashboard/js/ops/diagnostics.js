// ── Observability → Error log & diagnostics (admin: can_access_ops) ─────────────────────────
// GET /api/experience/ops/errors                      latest server 500s + browser errors
// GET /api/experience/ops/diagnostics/trade-analysis  runs each Trade Analysis step, reports failures
// A page shows "(ref abcd1234)" on a server error; type that ref in the search box to find it.
import { api } from './api.js';

function _esc(v) {
  return String(v ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function _time(iso) {
  if (!iso) return '—';
  const d = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z');
  return isNaN(d) ? _esc(iso) : d.toLocaleString();
}

function _set(id, html) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

export async function loadErrorLog() {
  const ref = (document.getElementById('obs-err-ref')?.value || '').trim();
  const qs = new URLSearchParams({ limit: '50' });
  if (ref.length >= 4) qs.set('trace_id', ref);
  _set('obs-errors', '<div class="loading">Loading…</div>');
  try {
    const data = await api(`/api/experience/ops/errors?${qs}`);
    const rows = (data && data.events) || [];
    if (!rows.length) {
      _set('obs-errors', `<div class="kpi-sub" style="padding:8px 0">${ref ? 'No error with that ref.' : 'No errors recorded.'}</div>`);
      return;
    }
    _set('obs-errors', `<table><thead><tr><th>Time</th><th>Kind</th><th>Ref</th><th>Request</th><th>Error</th></tr></thead><tbody>${
      rows.map(r => `<tr>
        <td style="white-space:nowrap">${_time(r.occurred_at)}</td>
        <td>${_esc(r.kind)}</td>
        <td style="font-family:var(--fm)">${_esc((r.trace_id || '').slice(0, 8)) || '—'}</td>
        <td style="font-family:var(--fm);word-break:break-all">${_esc(r.method || '')} ${_esc(r.path || '')}</td>
        <td><details><summary style="cursor:pointer"><strong>${_esc(r.error_type || '')}</strong> ${_esc((r.message || '').slice(0, 160))}</summary>
          <pre style="white-space:pre-wrap;font-size:11px;max-height:320px;overflow:auto;margin:6px 0">${_esc(r.detail || '')}</pre></details></td>
      </tr>`).join('')}</tbody></table>`);
  } catch (e) {
    _set('obs-errors', `<div class="kpi-sub" style="color:#dc2626">Error log could not be loaded: ${_esc(e.message)}</div>`);
  }
}

export async function runTradeAnalysisCheck() {
  const btn = document.getElementById('obs-diag-ta-btn');
  if (btn) btn.disabled = true;
  const t0 = Date.now();
  const tick = () => _set('obs-diag', `<div class="loading">Running Trade Analysis check… ${Math.round((Date.now() - t0) / 1000)} s</div>`);
  tick();
  const timer = setInterval(tick, 1000);
  try {
    const d = await api('/api/experience/ops/diagnostics/trade-analysis');
    clearInterval(timer);
    const steps = (d && d.steps) || [];
    _set('obs-diag', `<div class="kpi-sub" style="margin-bottom:6px">${d.ok ? 'All steps passed' : 'Some steps failed'} · ${_esc(Math.round(d.total_ms))} ms · ${_time(d.started_at)} · runs on your own data</div>
      <table><thead><tr><th>Group</th><th>Step</th><th>Result</th><th>ms</th><th>Rows</th><th>Reason / error</th></tr></thead><tbody>${
      steps.map(s => `<tr>
        <td>${_esc(s.group)}</td>
        <td>${_esc(s.name)}</td>
        <td style="color:${s.ok ? '#16a34a' : '#dc2626'};font-weight:600">${s.ok ? 'ok' : 'FAILED'}</td>
        <td>${_esc(Math.round(s.ms))}</td>
        <td>${s.rows == null ? '—' : _esc(s.rows)}</td>
        <td>${s.traceback
          ? `<details><summary style="cursor:pointer"><strong>${_esc(s.error_type)}</strong> ${_esc((s.message || '').slice(0, 200))}</summary>
             <pre style="white-space:pre-wrap;font-size:11px;max-height:320px;overflow:auto;margin:6px 0">${_esc(s.traceback)}</pre></details>`
          : _esc([s.reason, s.message].filter(Boolean).join(' — ')) || '—'}</td>
      </tr>`).join('')}</tbody></table>`);
  } catch (e) {
    clearInterval(timer);
    _set('obs-diag', `<div class="kpi-sub" style="color:#dc2626">Check could not run: ${_esc(e.message)}</div>`);
  } finally {
    if (btn) btn.disabled = false;
  }
}
