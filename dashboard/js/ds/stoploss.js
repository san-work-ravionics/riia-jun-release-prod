// ── DS Build page — stop-loss model panel (Feature 60) ──────────────────────
import { api } from './api.js';

const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const set = (id, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html; };
const instrument = () => document.getElementById('sl-instrument')?.value || 'ASML';
let timer = null;

function render(v) {
  const sel = document.getElementById('sl-instrument');
  if (sel) sel.innerHTML = v.instruments.map(i => `<option${i === v.instrument ? ' selected' : ''}>${esc(i)}</option>`).join('');
  const s = v.status;
  set('sl-status', `Status: <b>${esc(s.state)}</b>${s.stage ? ` — ${esc(s.stage)}` : ''}${s.message ? ` — ${esc(s.message)}` : ''}`);
  const t = v.own_test;
  if (!t) return set('sl-result', 'Not built yet.');
  let html = table(`Own test ${t.test_from} to ${t.test_to} (round ${t.round})`, t.verdict.text,
    ['Stop', 'Hit rate', 'Average result', 'Average loss', 'Stop distance'],
    Object.values(t.arms).map(a => [a.label, `${a.hit_rate_pct}%`, `${a.avg_result_pct}%`, `${a.avg_loss_pct}%`, `${a.avg_stop_distance_pct}%`]));
  const ap = v.applied;
  html += ap ? table(`On ASTA signals ${ap.test_from} to ${ap.test_to}`, ap.verdict.text,
    ['Stop', 'Return', 'Sharpe', 'Max drawdown', 'Trades'],
    Object.values(ap.arms).map(a => [a.label, `${a.return_pct}%`, a.sharpe, `${a.max_drawdown_pct}%`, a.trades]))
    : '<div>Not applied to ASTA signals yet.</div>';
  html += `<div>${v.validation ? `Validation run ${esc(v.validation.run_at.slice(0, 10))}, see the FnO page.` : 'Validation: locked.'}</div>`;
  set('sl-result', html);
}

function table(title, verdict, heads, rows) {
  return `<div style="margin:8px 0 4px">${esc(title)}: <b>${esc(verdict)}</b></div><table style="text-align:left"><thead><tr>`
    + heads.map(h => `<th>${esc(h)}</th>`).join('') + '</tr></thead><tbody>'
    + rows.map(r => `<tr>${r.map(c => `<td>${esc(c)}</td>`).join('')}</tr>`).join('') + '</tbody></table>';
}

const BUTTONS = ['btn-stoploss', 'btn-stoploss-apply', 'btn-stoploss-validate'];
const disable = on => BUTTONS.forEach(id => { const b = document.getElementById(id); if (b) b.disabled = on; });

export async function loadStoplossPanel() {
  clearTimeout(timer);
  try {
    const v = await api(`/api/experience/ds/stoploss?instrument=${encodeURIComponent(instrument())}`);
    render(v);
    const running = v.status.state === 'running';
    disable(running);
    if (running) timer = setTimeout(loadStoplossPanel, 3000);
  } catch (e) {
    set('sl-status', esc(e.message));
  }
}

async function start(action, body) {
  disable(true);
  set('sl-status', 'Starting…');
  try {
    await api(`/api/v1/workflow/stoploss/${encodeURIComponent(instrument())}/${action}`, 'POST', body);
    await loadStoplossPanel();
  } catch (e) {
    set('sl-status', esc(e.message));
    disable(false);
  }
}

export const buildStoploss = () => start('build', { note: document.getElementById('sl-note')?.value || '' });
export const applyStoploss = () => start('apply');
export function validateStoploss() {
  if (window.confirm('Run validation on 2025 onwards? It is recorded. Do this only when the test results are good.')) start('validate');
}
