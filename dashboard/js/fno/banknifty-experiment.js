// ── FnO Experiment — BankNifty Intraday (daily strangle: buy at open, exit at T / SL or close) ────────
// Backtest: /api/experience/fno/banknifty-experiment-backtest · All BSM (no bhav data for BANKNIFTY)

import {
  setEl, showError, pageInputs, commonKpis, renderKpis, renderCumChart, renderYearTable, setActiveTab,
  fetchBacktest, fmtRs, fmtSignedRs, fmtNum, pnlColor, exitBadge, sourceBadge,
  summaryFromEntries, withRecalcCum,
} from './experiment-common.js';

const P = 'bnexp';
export const BN_INTRADAY_PATH = '/api/experience/fno/banknifty-experiment-backtest';
const COLS = 17;

let _entries = [];
let _source = 'all';  // No BANKNIFTY bhav data yet — all entries are BSM; default to All

function _row(e) {
  return `
    <td>${e.date}</td>
    <td>${fmtNum(e.nifty_open)}</td>
    <td>${e.call_strike} <span style="color:var(--t3)">@${e.call_premium}</span></td>
    <td>${e.put_strike} <span style="color:var(--t3)">@${e.put_premium}</span></td>
    <td>${e.call_lots}C / ${e.put_lots}P</td>
    <td>${e.lot_size}</td>
    <td>${e.iv_pct}%</td>
    <td>${fmtRs(e.entry_cost)}</td>
    <td>${fmtRs(e.exit_value)}</td>
    <td style="color:${pnlColor(e.call_pnl)}">${fmtSignedRs(e.call_pnl)}</td>
    <td style="color:${pnlColor(e.put_pnl)}">${fmtSignedRs(e.put_pnl)}</td>
    <td><span style="font-weight:700;color:${e.winner === 'call' ? '#2563eb' : '#9333ea'}">${e.winner === 'call' ? 'CE' : 'PE'}</span></td>
    <td style="color:${pnlColor(e.day_pnl)};font-weight:600">${fmtSignedRs(e.day_pnl)}</td>
    <td>${fmtNum(e.trigger_spot)}</td>
    <td style="color:${pnlColor(e.cum_pnl)};font-weight:600">${fmtSignedRs(e.cum_pnl)}</td>
    <td>${exitBadge(e.exit_type)}</td>
    <td>${sourceBadge(e.price_source)}</td>`;
}

function _filtered() {
  return _source === 'nse' ? _entries.filter(e => e.price_source === 'nse')
       : _source === 'bsm' ? _entries.filter(e => e.price_source !== 'nse')
       : _entries;
}

function _renderAll() {
  const fe = _filtered();
  const k = commonKpis(summaryFromEntries(fe), pageInputs(P).capital);
  renderKpis(P, [...k.lead, k.source]);
  renderYearTable(P, _entries, _source, COLS, _row);
  renderCumChart(`${P}-cum-chart`, withRecalcCum(fe));
}

export async function loadBnExperiment() {
  setEl(`${P}-loading`, 'Loading backtest...');
  showError(P, '');
  const data = await fetchBacktest(P, BN_INTRADAY_PATH);
  setEl(`${P}-loading`, '');
  if (data.error) { showError(P, data.error); return; }

  _entries = data.entries;
  _renderAll();
  setActiveTab(P, _source);
}

export function setBnExpSource(src) {
  _source = src;
  setActiveTab(P, src);
  _renderAll();
}
