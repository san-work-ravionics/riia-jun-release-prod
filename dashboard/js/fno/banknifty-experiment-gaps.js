// ── FnO Experiment — BankNifty Gaps (strangle bought at 3 PM, held overnight for the gap) ─────────────
// Backtest: /api/experience/fno/banknifty-experiment-gap-backtest · All BSM (no bhav data for BANKNIFTY)

import {
  setEl, showError, pageInputs, commonKpis, renderKpis, renderCumChart, renderYearTable, setActiveTab,
  fetchBacktest, fmtRs, fmtSignedRs, fmtNum, pnlColor, exitBadge, sourceBadge,
  summaryFromEntries, withRecalcCum,
} from './experiment-common.js';

const P = 'bngap';
export const BN_GAPS_PATH = '/api/experience/fno/banknifty-experiment-gap-backtest';
const COLS = 18;
const WHEN = { open: 'at open', intraday: 'intraday', close: 'at close' };

let _entries = [];
let _source = 'all';  // No BANKNIFTY bhav data yet — all entries are BSM; default to All

function _gapCell(e) {
  const arrow = e.gap_dir === 'up' ? '▲' : e.gap_dir === 'down' ? '▼' : '•';
  const color = e.gap_dir === 'up' ? '#16a34a' : e.gap_dir === 'down' ? '#dc2626' : 'var(--t3)';
  return `<span style="color:${color};font-weight:600">${arrow} ${e.gap_pts >= 0 ? '+' : ''}${fmtNum(e.gap_pts)}</span>`
    + ` <span style="color:var(--t3)">(${e.gap_pct >= 0 ? '+' : ''}${e.gap_pct.toFixed(2)}%) → ${fmtNum(e.nifty_next_open)}</span>`;
}

function _row(e) {
  return `
    <td>${e.date}</td>
    <td>${e.exit_date}</td>
    <td style="text-align:right">${e.days_held}</td>
    <td>${fmtNum(e.nifty_entry)}</td>
    <td style="white-space:nowrap">${_gapCell(e)}</td>
    <td>${e.call_strike} <span style="color:var(--t3)">@${e.call_premium}</span></td>
    <td>${e.put_strike} <span style="color:var(--t3)">@${e.put_premium}</span></td>
    <td>${e.call_lots}C / ${e.put_lots}P</td>
    <td>${e.iv_pct}%</td>
    <td>${fmtRs(e.entry_cost)}</td>
    <td>${fmtRs(e.exit_value)}</td>
    <td style="color:${pnlColor(e.call_pnl)}">${fmtSignedRs(e.call_pnl)}</td>
    <td style="color:${pnlColor(e.put_pnl)}">${fmtSignedRs(e.put_pnl)}</td>
    <td style="color:${pnlColor(e.day_pnl)};font-weight:600">${fmtSignedRs(e.day_pnl)}</td>
    <td>${fmtNum(e.trigger_spot)}</td>
    <td style="color:${pnlColor(e.cum_pnl)};font-weight:600">${fmtSignedRs(e.cum_pnl)}</td>
    <td>${exitBadge(e.exit_type, WHEN[e.exit_when])}</td>
    <td>${sourceBadge(e.price_source)}</td>`;
}

let _openTrade = null;

function _filtered() {
  return _source === 'nse' ? _entries.filter(e => e.price_source === 'nse')
       : _source === 'bsm' ? _entries.filter(e => e.price_source !== 'nse')
       : _entries;
}

function _renderAll() {
  const fe = _filtered();
  const s = summaryFromEntries(fe);
  const k = commonKpis(s, pageInputs(P).capital);
  const n = fe.length;
  renderKpis(P, [
    ...k.lead,
    { val: fe.filter(e => e.exit_when === 'open').length, sub: 'exits at the open' },
    { val: `${fe.filter(e => e.gap_dir === 'up').length} / ${fe.filter(e => e.gap_dir === 'down').length}`, sub: 'gap up / gap down' },
    { val: n ? (fe.reduce((a, e) => a + (e.days_held || 1), 0) / n).toFixed(2) : '—', sub: 'avg days held' },
    k.source,
  ]);
  renderYearTable(P, _entries, _source, COLS, _row);
  renderCumChart(`${P}-cum-chart`, withRecalcCum(fe));
}

export async function loadBnGapExperiment() {
  setEl(`${P}-loading`, 'Loading backtest...');
  showError(P, '');
  const data = await fetchBacktest(P, BN_GAPS_PATH);
  setEl(`${P}-loading`, '');
  if (data.error) { showError(P, data.error); return; }

  _openTrade = data.summary.open_trade;
  const ot = _openTrade;
  setEl(`${P}-open-trade`, ot
    ? `Open position from ${ot.entry_date} (${ot.days_held} day(s) held, marked ${fmtSignedRs(ot.mark_pnl)}) — not counted until it exits.`
    : '');
  _entries = data.entries;
  _renderAll();
  setActiveTab(P, _source);
}

export function setBnGapSource(src) {
  _source = src;
  setActiveTab(P, src);
  _renderAll();
}
