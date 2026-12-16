// ── FnO Study — Rolling Index Futures Backtest (BANKNIFTY + NIFTY) ───────────
// Fetches /api/v1/experience/fno/study and renders per-instrument:
// 1. KPI strip (6 tiles): total P&L, put hedge effect, avg, downside, probability, breaches
// 2. Quarterly risk summary table with VaR vs actual + breach flag
// 3. Cumulative P&L chart
// 4. Contracts detail table with SAFE/BREACHED badges

import { apiFetch } from './api.js';
import { mkChart, C } from '../shared/charts.js';

const _fmtPts = v => v != null ? v.toLocaleString('en-IN', { maximumFractionDigits: 0 }) : '—';
const _fmtPct = v => v != null ? (v >= 0 ? '+' : '') + v.toFixed(1) + '%' : '—';
const _fmtDdMm = v => { if (!v) return '—'; const [,m,d] = v.split('-'); return `${d}-${m}`; };
const _fmtSigned = v => v != null ? (Math.round(v) > 0 ? '+' : '') + _fmtPts(v) : '—';
const _signColor = v => v == null ? '#64748b' : v >= 0 ? '#16a34a' : '#dc2626';

const _MONO = "padding:6px 8px;font-family:'IBM Plex Mono',monospace;font-size:11px";
const _NO_PRICE = '<span style="color:var(--t3);font-size:10px">no price</span>';

const _charts = {};

function _setEl(id, html) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

function _renderKpis(study) {
  const s = study.instrument;
  const closed = study.contracts.filter(c => c.status === 'closed');
  const open = study.contracts.filter(c => c.status === 'open');
  const avgPnl = closed.length > 0 ? study.total_pnl / closed.length : 0;
  const breaches = study.quarters.filter(q => q.var_breached === true).length;
  const totalQ = study.quarters.length;

  _setEl(`study-kpi-pnl-${s}`, `<div class="kpi-val" style="color:${study.total_pnl >= 0 ? '#16a34a' : '#dc2626'}">${_fmtPts(study.total_pnl)} pts</div><div class="kpi-sub">total P&L (${closed.length} closed + ${open.length} open)</div>`);

  const effect = study.hedge_effect_pts;
  _setEl(`study-kpi-protected-${s}`, `<div class="kpi-val" style="color:${_signColor(effect)}">${effect != null ? _fmtSigned(effect) + ' pts' : '—'}</div><div class="kpi-sub">Put + call hedge effect (${study.hedged_contracts} of ${study.total_contracts} contracts)</div>`);

  _setEl(`study-kpi-avg-${s}`, `<div class="kpi-val" style="color:${avgPnl >= 0 ? '#16a34a' : '#dc2626'}">${_fmtPts(avgPnl)} pts</div><div class="kpi-sub">avg P&L per contract</div>`);

  const qVar = study.quarterly_var_pct;
  const qLabel = study.quarter_label || '';
  _setEl(`study-kpi-downside-${s}`, `<div class="kpi-val" style="color:#dc2626">${qVar != null ? '−' + qVar.toFixed(1) + '%' : '—'}</div><div class="kpi-sub">Qtr Downside · ${qLabel}</div>`);

  const bProb = study.hist_breach_prob_pct;
  const probColor = bProb != null ? (bProb > 10 ? '#dc2626' : bProb > 5 ? '#d97706' : '#16a34a') : '#16a34a';
  _setEl(`study-kpi-probability-${s}`, `<div class="kpi-val" style="color:${probColor}">${bProb != null ? bProb.toFixed(1) + '%' : '—'}</div><div class="kpi-sub">Hist. Probability · ${qLabel}</div>`);

  _setEl(`study-kpi-breaches-${s}`, `<div class="kpi-val" style="color:${breaches > 0 ? '#dc2626' : '#16a34a'}">${breaches}/${totalQ}</div><div class="kpi-sub">quarters breached VaR</div>`);
}

function _renderQuarters(study) {
  const tbody = document.getElementById(`study-quarter-body-${study.instrument}`);
  if (!tbody) return;

  tbody.innerHTML = study.quarters.map(q => {
    const retColor = (q.actual_return_pct || 0) >= 0 ? '#16a34a' : '#dc2626';
    const breachBadge = q.var_breached === true
      ? '<span style="background:rgba(220,38,38,.1);color:#dc2626;padding:2px 6px;border-radius:100px;font-size:10px;font-weight:700">BREACHED</span>'
      : q.var_breached === false
        ? '<span style="background:rgba(22,163,74,.1);color:#16a34a;padding:2px 6px;border-radius:100px;font-size:10px;font-weight:700">SAFE</span>'
        : '—';
    const probColor = (q.hist_breach_prob_pct || 0) > 10 ? '#dc2626' : (q.hist_breach_prob_pct || 0) > 5 ? '#d97706' : '#16a34a';
    const hedgeBetter = q.hedged_pnl != null && q.hedged_pnl > q.total_pnl;
    const qRowStyle = hedgeBetter ? 'border-left:3px solid #16a34a;background:rgba(22,163,74,.04)' : '';

    return `<tr style="border-bottom:1px solid rgba(0,0,0,.06);${qRowStyle}">
      <td style="padding:8px;font-weight:700;font-family:var(--fm)">${q.quarter}</td>
      <td style="padding:8px;font-family:'IBM Plex Mono',monospace;font-size:11px;color:${retColor};font-weight:600">${_fmtPct(q.actual_return_pct)}</td>
      <td style="padding:8px;font-family:'IBM Plex Mono',monospace;font-size:11px;color:${_signColor(q.hedged_pnl)};font-weight:600">${q.hedged_pnl != null ? _fmtPts(q.hedged_pnl) : _NO_PRICE}</td>
      <td style="padding:8px;font-family:'IBM Plex Mono',monospace;font-size:11px;color:#dc2626">${q.quarterly_var_pct != null ? '−' + q.quarterly_var_pct.toFixed(1) + '%' : '—'}</td>
      <td style="padding:8px;font-family:'IBM Plex Mono',monospace;font-size:11px;color:${probColor}">${q.hist_breach_prob_pct != null ? q.hist_breach_prob_pct.toFixed(1) + '%' : '—'}</td>
      <td style="padding:8px;text-align:center">${breachBadge}</td>
    </tr>`;
  }).join('');
}

// Total row for one expiry year. Option legs and hedged P&L add only the contracts that have
// both prices, so the row says how many that is and what the future alone made on those.
function _yearTotal(year, rows, isOpen) {
  const sum = (list, key) => list.reduce((t, c) => t + (c[key] || 0), 0);
  const priced = rows.filter(c => c.hedged_pnl != null);
  const open = rows.filter(c => c.status === 'open').length;
  const total = sum(rows, 'pnl');
  const hedged = priced.length ? sum(priced, 'hedged_pnl') : null;
  const partial = priced.length < rows.length;
  const note = `${rows.length} contract${rows.length === 1 ? '' : 's'}${open ? `, ${open} open` : ''}${partial ? ` · ${priced.length} of ${rows.length} priced` : ''}`;
  const hedgedNote = partial && priced.length
    ? `<div style="color:var(--t3);font-size:9px">future alone on these: ${_fmtPts(sum(priced, 'pnl'))}</div>`
    : '';

  return `<tr data-year-toggle="${year}" style="cursor:pointer;border-top:2px solid rgba(0,0,0,.15);border-bottom:2px solid rgba(0,0,0,.15);background:var(--surface);font-weight:700">
      <td colspan="6" style="padding:7px 8px;font-family:var(--fm);font-size:12px"><button type="button" aria-expanded="${isOpen}" style="border:none;background:none;padding:0;cursor:pointer;color:inherit;font:inherit"><span data-year-arrow style="display:inline-block;width:14px">${isOpen ? '▾' : '▸'}</span>Total ${year}</button> <span style="font-weight:400;font-size:10px;color:var(--t3)">${note}</span></td>
      <td style="${_MONO};color:${_signColor(total)}">${_fmtPts(total)}</td>
      <td colspan="2"></td>
      <td></td>
      <td style="${_MONO}">${priced.length ? _fmtPts(sum(priced, 'put_premium')) : _NO_PRICE}</td>
      <td style="${_MONO}">${priced.length ? _fmtPts(sum(priced, 'put_value')) : _NO_PRICE}</td>
      <td></td>
      <td style="${_MONO}">${priced.length ? _fmtPts(sum(priced, 'call_premium')) : _NO_PRICE}</td>
      <td style="${_MONO}">${priced.length ? _fmtPts(sum(priced, 'call_value')) : _NO_PRICE}</td>
      <td style="${_MONO};color:${_signColor(hedged)}">${hedged != null ? _fmtPts(hedged) + hedgedNote : _NO_PRICE}</td>
      <td></td>
    </tr>`;
}

function _renderContracts(study) {
  const tbody = document.getElementById(`study-contracts-body-${study.instrument}`);
  if (!tbody) return;
  const varPct = study.quarterly_var_pct;

  const yearOf = c => `20${c.month_label.slice(-2)}`;  // expiry year, e.g. "Mar'26"

  // Each year is a collapsible group under its total row; only the current year starts open.
  const years = [...new Set(study.contracts.map(yearOf))];
  const thisYear = String(new Date().getFullYear());
  const openYear = years.includes(thisYear) ? thisYear : years[years.length - 1];

  tbody.innerHTML = study.contracts.map((c, i) => {
    const pnlColor = (c.pnl || 0) >= 0 ? '#16a34a' : '#dc2626';
    const mtmBadge = c.status === 'open'
      ? ' <span style="background:rgba(37,99,235,.1);color:#2563eb;padding:2px 6px;border-radius:100px;font-size:9px;font-weight:700">MTM</span>'
      : '';

    let statusBadge = '—';
    if (c.pnl_pct != null && varPct != null) {
      const breached = c.pnl_pct < -varPct;
      statusBadge = breached
        ? '<span style="background:rgba(220,38,38,.1);color:#dc2626;padding:2px 6px;border-radius:100px;font-size:10px;font-weight:700">BREACHED</span>'
        : '<span style="background:rgba(22,163,74,.1);color:#16a34a;padding:2px 6px;border-radius:100px;font-size:10px;font-weight:700">SAFE</span>';
    }

    const hedgeSaved = (c.hedged_pnl != null && c.pnl != null) ? c.hedged_pnl - c.pnl : null;
    const hedgeHelped = hedgeSaved != null && hedgeSaved > 0;
    const rowStyle = hedgeHelped ? 'border-left:3px solid #16a34a;background:rgba(22,163,74,.04)' : '';

    // Leg cells: premium with its source, value with its mark date.
    const premium = leg => c[`${leg}_premium`] == null ? _NO_PRICE
      : _fmtPts(c[`${leg}_premium`]) + (c[`${leg}_price_source`] === 'settlement'
        ? '<div style="color:#d97706;font-size:9px">settlement price</div>' : '');
    const value = leg => {
      if (c[`${leg}_value`] == null) return _NO_PRICE;
      const on = c[`${leg}_mark_date`];
      return _fmtPts(c[`${leg}_value`]) + (on
        ? `<div style="color:var(--t3);font-size:9px">as of ${_fmtDdMm(on)}${c[`${leg}_mark_source`] === 'settlement' ? ' · settlement price' : ''}</div>`
        : '');
    };
    const strike = leg => c[`${leg}_strike`] != null ? _fmtPts(c[`${leg}_strike`]) : _NO_PRICE;
    const sigma = c.sigma_pct == null ? '—'
      : `${c.sigma_pct.toFixed(2)}%<div style="color:var(--t3);font-size:9px;white-space:nowrap">${c.ann_vol_pct.toFixed(2)}% ÷ √12</div>`;
    const working = c.hedged_pnl == null ? ''
      : `<div style="color:var(--t3);font-size:9px;font-weight:400;white-space:nowrap">${_fmtPts(c.pnl)} + (${_fmtPts(c.put_value)} − ${_fmtPts(c.put_premium)}) + (${_fmtPts(c.call_premium)} − ${_fmtPts(c.call_value)})</div>`;

    const year = yearOf(c);
    const isOpen = year === openYear;
    const prev = study.contracts[i - 1];
    const totalRow = !prev || yearOf(prev) !== year
      ? _yearTotal(year, study.contracts.filter(x => yearOf(x) === year), isOpen)
      : '';

    return `${totalRow}<tr data-year="${year}" style="border-bottom:1px solid rgba(0,0,0,.05);${rowStyle}${isOpen ? '' : ';display:none'}">
      <td style="padding:6px 8px;font-weight:600;font-family:var(--fm);font-size:12px">${c.month_label}${mtmBadge}</td>
      <td style="${_MONO}">${_fmtDdMm(c.buy_date)}</td>
      <td style="${_MONO}">${_fmtPts(c.buy_spot)}</td>
      <td style="${_MONO}">${_fmtPts(c.buy_price)}</td>
      <td style="${_MONO}">${_fmtDdMm(c.expiry_date)}</td>
      <td style="${_MONO}">${_fmtDdMm(c.sell_date)}</td>
      <td style="${_MONO};font-weight:700;color:${pnlColor}">${_fmtPts(c.pnl)}</td>
      <td style="${_MONO};color:${pnlColor}">${_fmtPct(c.pnl_pct)}</td>
      <td style="${_MONO}">${sigma}</td>
      <td style="${_MONO}">${strike('put')}</td>
      <td style="${_MONO}">${premium('put')}</td>
      <td style="${_MONO}">${value('put')}</td>
      <td style="${_MONO}">${strike('call')}</td>
      <td style="${_MONO}">${premium('call')}</td>
      <td style="${_MONO}">${value('call')}</td>
      <td style="${_MONO};font-weight:700;color:${_signColor(c.hedged_pnl)}">${c.hedged_pnl != null ? _fmtPts(c.hedged_pnl) + working : _NO_PRICE}</td>
      <td style="padding:6px 8px;text-align:center">${statusBadge}</td>
    </tr>`;
  }).join('');

  tbody.onclick = e => {
    const header = e.target.closest('[data-year-toggle]');
    if (header) _toggleYear(tbody, header);
  };
}

function _toggleYear(tbody, header) {
  const button = header.querySelector('button');
  const open = button.getAttribute('aria-expanded') !== 'true';
  button.setAttribute('aria-expanded', String(open));
  header.querySelector('[data-year-arrow]').textContent = open ? '▾' : '▸';
  tbody.querySelectorAll(`tr[data-year="${header.dataset.yearToggle}"]`)
    .forEach(row => { row.style.display = open ? '' : 'none'; });
}

function _renderCumChart(study) {
  const canvasId = `study-cum-chart-${study.instrument}`;
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  if (_charts[canvasId]) { _charts[canvasId].destroy(); _charts[canvasId] = null; }
  if (!study.cumulative_pnl.length) return;

  const labels = study.cumulative_pnl.map(p => p.contract);
  const values = study.cumulative_pnl.map(p => p.pnl);
  const hedgedValues = study.cumulative_pnl.map(p => p.hedged_pnl); // null = gap, no price

  requestAnimationFrame(() => {
    _charts[canvasId] = mkChart(canvasId, {
      type: 'line',
      data: {
        labels,
        datasets: [{
          label: 'Actual P&L',
          data: values,
          borderColor: C.pink,
          borderWidth: 2.5,
          pointRadius: 3,
          pointBackgroundColor: values.map(v => v >= 0 ? C.green : C.red),
          tension: 0.2,
          fill: {
            target: 'origin',
            above: 'rgba(22,163,74,.08)',
            below: 'rgba(220,38,38,.08)',
          },
        }, {
          label: 'Hedged P&L',
          data: hedgedValues,
          borderColor: '#16a34a',
          borderWidth: 2,
          borderDash: [5, 3],
          pointRadius: 2,
          pointBackgroundColor: '#16a34a',
          tension: 0.2,
          fill: false,
        }],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { display: true, position: 'top', labels: { boxWidth: 14, font: { family: 'IBM Plex Mono', size: 9 } } },
          tooltip: {
            callbacks: {
              label: ctx => `${ctx.dataset.label}: ${_fmtPts(ctx.parsed.y)} pts`,
            }
          },
        },
        scales: {
          x: { grid: { color: 'rgba(0,0,0,.04)' }, ticks: { font: { family: 'IBM Plex Mono', size: 9 } } },
          y: { grid: { color: 'rgba(0,0,0,.04)' }, ticks: { font: { family: 'IBM Plex Mono', size: 9 }, callback: v => v.toLocaleString('en-IN') } },
        },
      },
    });
  });
}

export async function loadStudy() {
  _setEl('study-loading', 'Loading study data…');
  const errEl = document.getElementById('study-error');
  if (errEl) errEl.style.display = 'none';

  try {
    const data = await apiFetch('/api/v1/experience/fno/study');
    _setEl('study-loading', '');

    if (!data || !data.studies || !data.studies.length) {
      _setEl('study-loading', 'No data available for the study period.');
      return;
    }

    for (const study of data.studies) {
      _renderKpis(study);
      _renderQuarters(study);
      _renderContracts(study);
      _renderCumChart(study);
    }
  } catch (e) {
    _setEl('study-loading', '');
    if (errEl) { errEl.style.display = ''; errEl.textContent = 'Failed to load study: ' + e.message; }
    console.error('[Study] load error:', e);
  }
}
