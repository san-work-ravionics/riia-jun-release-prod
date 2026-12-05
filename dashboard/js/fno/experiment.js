// ── FnO Experiment — Nifty Options Strangle Backtest ──────────────────────────
// Backtest via RITA backend: /api/experience/fno/experiment-backtest
// Data refresh via fno-margin-fetch middleware: /api/experiment/fetch-data

import { apiFetch, api } from './api.js';
import { mkChart } from '../shared/charts.js';

const _fmtRs = v => v != null ? '₹' + Math.abs(v).toLocaleString('en-IN', { maximumFractionDigits: 0 }) : '—';
const _fmtPct = v => v != null ? (v >= 0 ? '+' : '') + v.toFixed(1) + '%' : '—';
const _fmtNum = v => v != null ? v.toLocaleString('en-IN', { maximumFractionDigits: 0 }) : '—';

function _setEl(id, html) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

function _pnlColor(v) {
  return v >= 0 ? '#16a34a' : '#dc2626';
}

function _exitBadge(t) {
  const colors = {
    target: { bg: 'rgba(22,163,74,.1)', fg: '#16a34a', label: 'TARGET' },
    sl:     { bg: 'rgba(220,38,38,.1)', fg: '#dc2626', label: 'SL' },
    time:   { bg: 'rgba(100,116,139,.1)', fg: '#64748b', label: '3PM' },
  };
  const c = colors[t] || colors.time;
  return `<span style="background:${c.bg};color:${c.fg};padding:2px 6px;border-radius:100px;font-size:10px;font-weight:700">${c.label}</span>`;
}

function _sourceBadge(s) {
  if (s === 'nse') {
    return '<span style="background:rgba(37,99,235,.1);color:#2563eb;padding:1px 5px;border-radius:100px;font-size:9px;font-weight:700">NSE</span>';
  }
  return '<span style="background:rgba(245,158,11,.1);color:#d97706;padding:1px 5px;border-radius:100px;font-size:9px;font-weight:700">BSM</span>';
}

function _renderChart(entries) {
  if (!entries.length) return;

  const labels = entries.map(e => e.date.slice(5));
  const data = entries.map(e => e.cum_pnl);

  mkChart('exp-cum-chart', {
    type: 'line',
    data: {
      labels,
      datasets: [{
        label: 'Cumulative P&L',
        data,
        borderColor: data[data.length - 1] >= 0 ? '#16a34a' : '#dc2626',
        backgroundColor: (data[data.length - 1] >= 0 ? 'rgba(22,163,74,' : 'rgba(220,38,38,') + '0.08)',
        fill: true,
        tension: 0.3,
        pointRadius: 0,
        borderWidth: 2,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { maxTicksLimit: 12, font: { size: 10 } }, grid: { display: false } },
        y: { ticks: { font: { size: 10 }, callback: v => '₹' + (v / 1000).toFixed(0) + 'k' }, grid: { color: 'rgba(0,0,0,.06)' } },
      },
    },
  });
}

function _renderSummary(s) {
  const capital = parseFloat(document.getElementById('exp-capital')?.value) || 15000;
  const returnPct = capital > 0 ? (s.total_pnl / capital) * 100 : 0;
  const finalVal = capital + s.total_pnl;

  _setEl('exp-kpi-capital', `<div class="kpi-val">${_fmtRs(capital)}</div><div class="kpi-sub">starting capital</div>`);
  _setEl('exp-kpi-pnl', `<div class="kpi-val" style="color:${_pnlColor(s.total_pnl)}">${s.total_pnl >= 0 ? '+' : '-'}${_fmtRs(s.total_pnl)}</div><div class="kpi-sub">total P&L</div>`);
  _setEl('exp-kpi-final', `<div class="kpi-val" style="color:${_pnlColor(s.total_pnl)}">${_fmtRs(finalVal)}</div><div class="kpi-sub">final value</div>`);
  _setEl('exp-kpi-return', `<div class="kpi-val" style="color:${_pnlColor(returnPct)}">${_fmtPct(returnPct)}</div><div class="kpi-sub">return on capital</div>`);
  _setEl('exp-kpi-winrate', `<div class="kpi-val" style="color:${s.win_rate_pct >= 50 ? '#16a34a' : '#dc2626'}">${s.win_rate_pct}%</div><div class="kpi-sub">${s.wins}W / ${s.losses}L</div>`);
  _setEl('exp-kpi-trades', `<div class="kpi-val">${s.total_trades}</div><div class="kpi-sub">total trades</div>`);
  _setEl('exp-kpi-avg', `<div class="kpi-val" style="color:${_pnlColor(s.avg_pnl)}">${_fmtRs(s.avg_pnl)}</div><div class="kpi-sub">avg per trade</div>`);
  _setEl('exp-kpi-target', `<div class="kpi-val" style="color:#16a34a">${s.target_hits}</div><div class="kpi-sub">target hits</div>`);
  _setEl('exp-kpi-sl', `<div class="kpi-val" style="color:#dc2626">${s.sl_hits}</div><div class="kpi-sub">stop-loss hits</div>`);

  const realPct = s.total_trades > 0 ? ((s.real_price_days / s.total_trades) * 100).toFixed(0) : 0;
  _setEl('exp-kpi-source', `<div class="kpi-val">${realPct}%</div><div class="kpi-sub">${s.real_price_days} NSE / ${s.bsm_price_days} BSM</div>`);
}

function _renderTable(entries, filter) {
  const tbody = document.getElementById('exp-table-body');
  if (!tbody) return;

  const filtered = filter === 'nse'
    ? entries.filter(e => e.price_source === 'nse')
    : entries;

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="17" style="text-align:center;padding:24px;color:#64748b">
      ${filter === 'nse' ? 'No NSE real-price data available. Run <code>fetch_nse_bhav.py</code> to download Bhav copy data.' : 'No entries.'}
    </td></tr>`;
    return;
  }

  // grouped by year, newest year first; inside a year newest day first; each year opens with a summary row
  const byYear = new Map();
  filtered.slice().sort((a, b) => b.date.localeCompare(a.date)).forEach(e => {
    const y = e.date.slice(0, 4);
    if (!byYear.has(y)) byYear.set(y, []);
    byYear.get(y).push(e);
  });
  tbody.innerHTML = [...byYear.entries()]
    .map(([year, rows]) => _yearRow(year, rows) + rows.map(e => _entryRow(e, year)).join('')).join('');
  _bindYearToggle(tbody);
}

// Years start collapsed; a click on a year row shows / hides its days.  Open years are remembered across
// re-renders (tab switch, re-run).
const _openYears = new Set();

function _bindYearToggle(tbody) {
  if (tbody.dataset.yearToggle) return;
  tbody.dataset.yearToggle = '1';
  const toggle = row => {
    const year = row.dataset.year;
    const open = !_openYears.has(year);
    if (open) _openYears.add(year); else _openYears.delete(year);
    row.setAttribute('aria-expanded', String(open));
    row.querySelector('.exp-year-caret').textContent = open ? '▾' : '▸';
    tbody.querySelectorAll(`tr[data-year-of="${year}"]`).forEach(tr => { tr.hidden = !open; });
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

function _yearRow(year, rows) {
  const pnl = rows.reduce((s, e) => s + (e.day_pnl || 0), 0);
  const wins = rows.filter(e => e.day_pnl > 0).length;
  const open = _openYears.has(year);
  return `<tr class="exp-year-row" data-year="${year}" role="button" tabindex="0" aria-expanded="${open}" style="cursor:pointer">
    <td colspan="17" style="padding:8px;background:var(--surface2,rgba(0,0,0,.04));border-top:2px solid rgba(0,0,0,.08);font-family:var(--fm);font-size:12px">
      <span class="exp-year-caret" style="display:inline-block;width:14px;color:var(--t3)">${open ? '▾' : '▸'}</span>
      <b style="font-size:13px">${year}</b>
      <span style="color:var(--t3);margin-left:12px">${rows.length} trades · ${wins}W / ${rows.length - wins}L</span>
      <span style="margin-left:12px;font-weight:600;color:${_pnlColor(pnl)}">${pnl >= 0 ? '+' : '-'}${_fmtRs(pnl)}</span>
    </td>
  </tr>`;
}

function _entryRow(e, year) {
  return `
    <tr data-year-of="${year}"${_openYears.has(year) ? '' : ' hidden'}>
      <td>${e.date}</td>
      <td>${_fmtNum(e.nifty_open)}</td>
      <td>${e.call_strike} <span style="color:var(--t3)">@${e.call_premium}</span></td>
      <td>${e.put_strike} <span style="color:var(--t3)">@${e.put_premium}</span></td>
      <td>${e.call_lots}C / ${e.put_lots}P</td>
      <td>${e.lot_size}</td>
      <td>${e.iv_pct}%</td>
      <td>${_fmtRs(e.entry_cost)}</td>
      <td>${_fmtRs(e.exit_value)}</td>
      <td style="color:${_pnlColor(e.call_pnl)}">${e.call_pnl >= 0 ? '+' : '-'}${_fmtRs(e.call_pnl)}</td>
      <td style="color:${_pnlColor(e.put_pnl)}">${e.put_pnl >= 0 ? '+' : '-'}${_fmtRs(e.put_pnl)}</td>
      <td><span style="font-weight:700;color:${e.winner === 'call' ? '#2563eb' : '#9333ea'}">${e.winner === 'call' ? 'CE' : 'PE'}</span></td>
      <td style="color:${_pnlColor(e.day_pnl)};font-weight:600">${e.day_pnl >= 0 ? '+' : '-'}${_fmtRs(e.day_pnl)}</td>
      <td>${_fmtNum(e.trigger_spot)}</td>
      <td style="color:${_pnlColor(e.cum_pnl)};font-weight:600">${e.cum_pnl >= 0 ? '+' : '-'}${_fmtRs(e.cum_pnl)}</td>
      <td>${_exitBadge(e.exit_type)}</td>
      <td>${_sourceBadge(e.price_source)}</td>
    </tr>
  `;
}

let _lastEntries = [];
let _activeTab = 'backtest';

function _switchTab(tab) {
  _activeTab = tab;
  document.querySelectorAll('.exp-tab-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tab === tab);
  });
  _renderTable(_lastEntries, tab === 'valid' ? 'nse' : 'all');
}

export async function loadExperiment() {
  const target = document.getElementById('exp-target')?.value || 15;
  const sl = document.getElementById('exp-sl')?.value || 5;

  _setEl('exp-loading', 'Loading backtest...');
  _setEl('exp-error', '');
  const errEl = document.getElementById('exp-error');
  if (errEl) errEl.style.display = 'none';

  const data = await apiFetch(`/api/experience/fno/experiment-backtest?target_pct=${target}&sl_pct=${sl}`);
  _setEl('exp-loading', '');

  if (!data) {
    if (errEl) { errEl.textContent = 'Backtest endpoint unreachable'; errEl.style.display = 'block'; }
    return;
  }
  if (data.error) {
    if (errEl) { errEl.textContent = data.error; errEl.style.display = 'block'; }
    return;
  }

  _lastEntries = data.entries;
  _renderSummary(data.summary);
  _renderTable(data.entries, _activeTab === 'valid' ? 'nse' : 'all');
  _renderChart(data.entries);
}

export async function fetchExpData() {
  _setEl('exp-fetch-status', 'Fetching from Kite API...');
  const data = await api('/api/v1/workflow/fno/experiment-fetch-data', { method: 'POST', body: JSON.stringify({}) });
  if (!data) {
    _setEl('exp-fetch-status', '✗ Cannot reach Kite — not logged in or session expired');
    return;
  }
  if (data.rows != null) {
    _setEl('exp-fetch-status', `✓ ${data.added ?? 0} new day(s) · ${data.rows} trading days stored`);
    loadExperiment();
  } else {
    _setEl('exp-fetch-status', `✗ ${data.detail || 'Unknown error'}`);
  }
}

export function switchExpTab(tab) {
  _switchTab(tab);
}
