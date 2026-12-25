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
  const c = v.check;
  if (!c) return set('sl-result', 'No test result yet.');
  const rows = Object.values(c.arms).map(a => `<tr><td>${esc(a.label)}</td><td>${a.return_pct}%</td><td>${a.sharpe}</td>`
    + `<td>${a.max_drawdown_pct}%</td><td>${a.trades}</td><td>${a.win_rate_pct}%</td></tr>`).join('');
  set('sl-result', `<div style="margin-bottom:6px"><b>${esc(c.verdict.text)}</b></div>`
    + `<div style="margin-bottom:6px">Test ${esc(c.test_from)} to ${esc(c.test_to)}, signal model ${esc(c.signal_model)}.</div>`
    + '<table style="text-align:left"><thead><tr><th>Stop</th><th>Return</th><th>Sharpe</th><th>Max drawdown</th>'
    + `<th>Trades</th><th>Win rate</th></tr></thead><tbody>${rows}</tbody></table>`);
}

export async function loadStoplossPanel() {
  clearTimeout(timer);
  try {
    const v = await api(`/api/experience/ds/stoploss?instrument=${encodeURIComponent(instrument())}`);
    render(v);
    const running = v.status.state === 'running';
    const btn = document.getElementById('btn-stoploss');
    if (btn) btn.disabled = running;
    if (running) timer = setTimeout(loadStoplossPanel, 3000);
  } catch (e) {
    set('sl-status', esc(e.message));
  }
}

export async function buildStoploss() {
  const btn = document.getElementById('btn-stoploss');
  if (btn) btn.disabled = true;
  set('sl-status', 'Starting…');
  try {
    await api(`/api/v1/workflow/stoploss/${encodeURIComponent(instrument())}/build`, 'POST');
    await loadStoplossPanel();
  } catch (e) {
    set('sl-status', esc(e.message));
    if (btn) btn.disabled = false;
  }
}
