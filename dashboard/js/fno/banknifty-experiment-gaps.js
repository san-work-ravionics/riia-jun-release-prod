// ── FnO Experiment — BankNifty Gaps (strangle bought at 3 PM, held overnight for the gap) ─────────────
// Backtest: /api/experience/fno/banknifty-experiment-gap-backtest · All BSM (no bhav data for BANKNIFTY)

import {
  setEl, showError, pageInputs, commonKpis, renderKpis, renderCumChart, renderYearTable, setActiveTab,
  fetchBacktest, fmtRs, fmtSignedRs, fmtNum, pnlColor, exitBadge, sourceBadge,
} from './experiment-common.js';

const P = 'bngap';
export const BN_GAPS_PATH = '/api/experience/fno/banknifty-experiment-gap-backtest';
const COLS = 18;
const WHEN = { open: 'at open', intraday: 'intraday', close: 'at close' };

let _entries = [];
let _source = 'nse';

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

function _renderTable() {
  renderYearTable(P, _entries, _source, COLS, _row);
}

export async function loadBnGapExperiment() {
  setEl(`${P}-loading`, 'Loading backtest...');
  showError(P, '');
  const data = await fetchBacktest(P, BN_GAPS_PATH);
  setEl(`${P}-loading`, '');
  if (data.error) { showError(P, data.error); return; }

  const s = data.summary;
  const k = commonKpis(s, pageInputs(P).capital);
  renderKpis(P, [
    ...k.lead,
    { val: s.exits_at_open, sub: 'exits at the open' },
    { val: `${s.gap_up_trades} / ${s.gap_down_trades}`, sub: 'gap up / gap down' },
    { val: s.avg_days_held.toFixed(2), sub: 'avg days held' },
    k.source,
  ]);
  const ot = s.open_trade;
  setEl(`${P}-open-trade`, ot
    ? `Open position from ${ot.entry_date} (${ot.days_held} day(s) held, marked ${fmtSignedRs(ot.mark_pnl)}) — not counted until it exits.`
    : '');
  _entries = data.entries;
  _renderTable();
  setActiveTab(P, _source);
  renderCumChart(`${P}-cum-chart`, data.entries);
}

export function setBnGapSource(src) {
  _source = src;
  setActiveTab(P, src);
  _renderTable();
}
