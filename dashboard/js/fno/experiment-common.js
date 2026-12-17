// ── FnO Experiment — shared rendering for the Intraday and Gaps pages and the Experiment summary ──────
// Each page uses its own id prefix (Intraday: "exp", Gaps: "gap"): <p>-capital / -target / -sl inputs,
// <p>-loading, <p>-error, <p>-kpis, <p>-cum-chart, <p>-table-body and .<p>-tab-btn buttons.

import { apiFetch } from './api.js';
import { mkChart } from '../shared/charts.js';

export const fmtRs = v => v != null ? '₹' + Math.abs(v).toLocaleString('en-IN', { maximumFractionDigits: 0 }) : '—';
export const fmtSignedRs = v => v != null ? (v >= 0 ? '+' : '-') + fmtRs(v) : '—';
export const fmtPct = v => v != null ? (v >= 0 ? '+' : '') + v.toFixed(1) + '%' : '—';
export const fmtNum = v => v != null ? v.toLocaleString('en-IN', { maximumFractionDigits: 0 }) : '—';
export const pnlColor = v => v >= 0 ? '#16a34a' : '#dc2626';

export function setEl(id, html) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

/** The target %, stop-loss % and capital typed on a page (defaults when the page was never opened). */
export function pageInputs(p) {
  const num = (id, d) => parseFloat(document.getElementById(`${p}-${id}`)?.value) || d;
  return { target: num('target', 15), sl: num('sl', 5), capital: num('capital', 15000) };
}

export function showError(p, msg) {
  const el = document.getElementById(`${p}-error`);
  if (!el) return;
  el.textContent = msg || '';
  el.style.display = msg ? 'block' : 'none';
}

export function sourceBadge(s) {
  return s === 'nse'
    ? '<span style="background:rgba(37,99,235,.1);color:#2563eb;padding:1px 5px;border-radius:100px;font-size:9px;font-weight:700">NSE</span>'
    : '<span style="background:rgba(245,158,11,.1);color:#d97706;padding:1px 5px;border-radius:100px;font-size:9px;font-weight:700">BSM</span>';
}

const _EXIT = {
  target: { bg: 'rgba(22,163,74,.1)', fg: '#16a34a', label: 'TARGET' },
  sl:     { bg: 'rgba(220,38,38,.1)', fg: '#dc2626', label: 'SL' },
  time:   { bg: 'rgba(100,116,139,.1)', fg: '#64748b', label: '3PM' },
  expiry: { bg: 'rgba(100,116,139,.1)', fg: '#64748b', label: 'EXPIRY' },
};

export function exitBadge(t, note) {
  const c = _EXIT[t] || _EXIT.time;
  return `<span style="background:${c.bg};color:${c.fg};padding:2px 6px;border-radius:100px;font-size:10px;font-weight:700">${c.label}</span>`
    + (note ? `<div style="font-size:9px;color:var(--t3);margin-top:2px">${note}</div>` : '');
}

/** Headline numbers both pages and the summary panels share. */
export function headline(s, capital) {
  const ret = capital > 0 ? (s.total_pnl / capital) * 100 : 0;
  const realPct = s.total_trades > 0 ? Math.round((s.real_price_days / s.total_trades) * 100) : 0;
  return { ret, final: capital + s.total_pnl, realPct };
}

/** KPI cards: [{ val, sub, color? }] into <p>-kpis. */
export function renderKpis(p, kpis) {
  setEl(`${p}-kpis`, kpis.map(k => `
    <div class="card" style="flex:1 1 0;min-width:100px;text-align:center;padding:12px">
      <div class="kpi-val"${k.color ? ` style="color:${k.color}"` : ''}>${k.val}</div><div class="kpi-sub">${k.sub}</div>
    </div>`).join(''));
}

/** The KPI cards common to both experiments (page-specific cards are inserted by the caller). */
export function commonKpis(s, capital) {
  const h = headline(s, capital);
  return {
    lead: [
      { val: fmtRs(capital), sub: 'starting capital' },
      { val: fmtSignedRs(s.total_pnl), sub: 'total P&L', color: pnlColor(s.total_pnl) },
      { val: fmtRs(h.final), sub: 'final value', color: pnlColor(s.total_pnl) },
      { val: fmtPct(h.ret), sub: 'return on capital', color: pnlColor(h.ret) },
      { val: `${s.win_rate_pct}%`, sub: `${s.wins}W / ${s.losses}L`, color: s.win_rate_pct >= 50 ? '#16a34a' : '#dc2626' },
      { val: s.total_trades, sub: 'total trades' },
      { val: fmtSignedRs(s.avg_pnl), sub: 'avg per trade', color: pnlColor(s.avg_pnl) },
      { val: s.target_hits, sub: 'target hits', color: '#16a34a' },
      { val: s.sl_hits, sub: 'stop-loss hits', color: '#dc2626' },
    ],
    source: { val: `${h.realPct}%`, sub: `${s.real_price_days} NSE / ${s.bsm_price_days} BSM` },
  };
}

/** Derive a summary object from a (possibly filtered) entries array. */
export function summaryFromEntries(entries) {
  const n = entries.length;
  const wins = entries.filter(e => e.day_pnl > 0).length;
  const total_pnl = entries.reduce((s, e) => s + (e.day_pnl || 0), 0);
  const real = entries.filter(e => e.price_source === 'nse').length;
  return {
    total_pnl,
    wins,
    losses: n - wins,
    win_rate_pct: n ? Math.round((wins / n) * 100) : 0,
    total_trades: n,
    avg_pnl: n ? total_pnl / n : 0,
    target_hits: entries.filter(e => e.exit_type === 'target').length,
    sl_hits: entries.filter(e => e.exit_type === 'sl').length,
    real_price_days: real,
    bsm_price_days: n - real,
  };
}

/** Return entries with cum_pnl recalculated (for filtered views). */
export function withRecalcCum(entries) {
  let cum = 0;
  return entries.map(e => ({ ...e, cum_pnl: (cum += (e.day_pnl || 0)) }));
}

export function renderCumChart(canvasId, entries) {
  if (!entries.length) return;
  const data = entries.map(e => e.cum_pnl);
  const up = data[data.length - 1] >= 0;
  mkChart(canvasId, {
    type: 'line',
    data: {
      labels: entries.map(e => e.date),
      datasets: [{
        label: 'Cumulative P&L', data,
        borderColor: up ? '#16a34a' : '#dc2626',
        backgroundColor: up ? 'rgba(22,163,74,0.08)' : 'rgba(220,38,38,0.08)',
        fill: true, tension: 0.3, pointRadius: 0, borderWidth: 2,
      }],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { maxTicksLimit: 12, font: { size: 10 } }, grid: { display: false } },
        y: { ticks: { font: { size: 10 }, callback: v => '₹' + (v / 1000).toFixed(0) + 'k' }, grid: { color: 'rgba(0,0,0,.06)' } },
      },
    },
  });
}

// ── Log table grouped by year (newest first), years collapsible and starting collapsed ──────────────
const _openYears = {};   // prefix -> Set of open years (kept across re-renders)

/** rowHtml(entry) returns the row's <td> cells; cols = column count.
 *  source: 'nse' | 'bsm' | 'all' */
export function renderYearTable(p, entries, source, cols, rowHtml) {
  const tbody = document.getElementById(`${p}-table-body`);
  if (!tbody) return;
  const open = _openYears[p] || (_openYears[p] = new Set());
  const src = source === true ? 'nse' : source === false ? 'all' : (source || 'all');
  const rows = src === 'nse' ? entries.filter(e => e.price_source === 'nse')
             : src === 'bsm' ? entries.filter(e => e.price_source !== 'nse')
             : entries;
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="${cols}" style="text-align:center;padding:24px;color:#64748b">${
      src === 'nse' ? 'No trades on real NSE prices.' : src === 'bsm' ? 'No trades on BSM estimates.' : 'No entries.'}</td></tr>`;
    return;
  }
  const byYear = new Map();
  rows.slice().sort((a, b) => b.date.localeCompare(a.date)).forEach(e => {
    const y = e.date.slice(0, 4);
    if (!byYear.has(y)) byYear.set(y, []);
    byYear.get(y).push(e);
  });
  tbody.innerHTML = [...byYear.entries()].map(([year, list]) => {
    const pnl = list.reduce((s, e) => s + (e.day_pnl || 0), 0);
    const wins = list.filter(e => e.day_pnl > 0).length;
    const isOpen = open.has(year);
    return `<tr class="exp-year-row" data-year="${year}" role="button" tabindex="0" aria-expanded="${isOpen}" style="cursor:pointer">
      <td colspan="${cols}" style="padding:8px;background:var(--surface2,rgba(0,0,0,.04));border-top:2px solid rgba(0,0,0,.08);font-family:var(--fm);font-size:12px">
        <span class="exp-year-caret" style="display:inline-block;width:14px;color:var(--t3)">${isOpen ? '▾' : '▸'}</span>
        <b style="font-size:13px">${year}</b>
        <span style="color:var(--t3);margin-left:12px">${list.length} trades · ${wins}W / ${list.length - wins}L</span>
        <span style="margin-left:12px;font-weight:600;color:${pnlColor(pnl)}">${fmtSignedRs(pnl)}</span>
      </td></tr>`
      + list.map(e => `<tr data-year-of="${year}"${isOpen ? '' : ' hidden'}>${rowHtml(e)}</tr>`).join('');
  }).join('');

  if (tbody.dataset.yearToggle) return;
  tbody.dataset.yearToggle = '1';
  const toggle = row => {
    const year = row.dataset.year;
    const nowOpen = !open.has(year);
    if (nowOpen) open.add(year); else open.delete(year);
    row.setAttribute('aria-expanded', String(nowOpen));
    row.querySelector('.exp-year-caret').textContent = nowOpen ? '▾' : '▸';
    tbody.querySelectorAll(`tr[data-year-of="${year}"]`).forEach(tr => { tr.hidden = !nowOpen; });
  };
  tbody.addEventListener('click', e => {
    const row = e.target.closest('tr.exp-year-row');
    if (row) toggle(row);
  });
  tbody.addEventListener('keydown', e => {
    const row = e.target.closest('tr.exp-year-row');
    if (row && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); toggle(row); }
  });
}

export function setActiveTab(p, tab) {
  document.querySelectorAll(`.${p}-tab-btn`).forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
}

/** Run one experiment endpoint with a page's inputs; null + error shown on failure. */
export async function fetchBacktest(p, path) {
  const { target, sl } = pageInputs(p);
  const data = await apiFetch(`${path}?target_pct=${target}&sl_pct=${sl}`);
  if (!data) return { error: 'Backtest failed: the server returned an error or could not be reached' };
  if (data.error || data.detail) return { error: data.error || String(data.detail) };
  return data;
}
