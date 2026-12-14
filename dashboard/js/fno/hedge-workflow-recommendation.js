// ── Hedge Workflow — Recommendation step (F39 Phase 3) ───────────────────────
// Hedge Advisor (GET /api/v1/experience/fno/hedge-reasoning) shown as the ORIGINAL
// 7-agent reasoning screen (hedge-reasoning.js: vertical agent panels, typewriter +
// Skip to Verdict, final verdict) for the workflow's selected instrument, plus a per-holding selection table (hedged? + strategy) fed by portfolio-hedge.
//
// Refresh strategy: on step entry only (no polling). The advisor is re-fetched only
// when its cache key `${instrumentId}|${nShares}` changes, or on "Re-run".

import { api, apiFetch } from './api.js';
import { setEl } from '../shared/utils.js';
import { state } from './state.js';
import { haShowReasoning, haShowLoading, haShowError, haClear } from './hedge-reasoning.js';
import { renderInstrumentTiles } from './hedge-instrument-tiles.js';
import { nSharesInfo, sharesNotice, hedgeLabel, hedgeType, estRisk } from './hedge-calc.js';
import { hwMarkDirty, STRATEGY_LABELS } from './hedge-workflow-save.js';
import { CCY_SYMBOL, pSym, getPortfolioCurrency } from '../shared/portfolio-currency.js';
import { fxForInstrument } from '../shared/fx.js';

let _recToken = 0;

function _hw() { return state.hedgeWorkflow; }

function _esc(v) {
  return String(v ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function _holding(id) {
  return (_hw().portfolioHoldings || []).find((h) => h.instrument_id === id) || null;
}

// {shares, reason} for a held instrument (null when not held). shares null + reason 'fx' →
// "FX rate unavailable" (F44 P2 review #2: never an invented count).
function _sharesInfoFor(id) {
  const h = _holding(id);
  if (!h) return null;
  return nSharesInfo(h, _hw().instruments[id], _hw().totalValueEur, fxForInstrument(getPortfolioCurrency(), _hw().instruments[id]));
}

// nShares for the advisor request: the user's real holding, never invented.
function _nSharesFor(id) {
  return _sharesInfoFor(id)?.shares ?? null;
}

// Caveat line under the advisor: no holding, or a holding whose share count cannot be derived.
function _recNote(id) {
  const info = _sharesInfoFor(id);
  if (!info) return `<span style="opacity:.7">No equity holding for this instrument — amounts are illustrative.</span>`;
  const notice = sharesNotice(info);
  return notice ? `<span style="opacity:.7">${_esc(notice)} — amounts are illustrative.</span>` : '';
}

function _cta() {
  return `<div class="kpi-sub">No holdings yet — build a portfolio first.</div>
    <button onclick="document.querySelector('.nav-item[data-page=\\'equity-scenarios\\']')?.click()"
      style="margin-top:8px;padding:6px 16px;border:none;border-radius:6px;background:var(--p03);color:#fff;font-family:var(--fm);font-size:12px;font-weight:600;cursor:pointer">
      Go to Portfolio Builder
    </button>`;
}

async function _fetchPortfolioHedge() {
  const hw = _hw();
  let url = `/api/v1/experience/fno/portfolio-hedge?coverage=${hw.coverage}`;
  if (hw.totalValueEur != null) url += `&total_value=${hw.totalValueEur}&total_value_eur=${hw.totalValueEur}`;
  return api(url).catch(() => null);
}

// Default strategy per holding (same rule as the old Portfolio Hedge page);
// never overwrites a choice the user already made this session.
function _ensureSelections() {
  const hw = _hw();
  const rows = hw.apiHedge?.holdings || [];
  for (const h of rows) {
    if (!(h.instrument_id in hw.selections)) {
      hw.selections[h.instrument_id] = (h.risk_score ?? 2) >= 3 ? 'put_buy' : 'call_sell';
    }
  }
  for (const h of hw.portfolioHoldings || []) {
    if (!(h.instrument_id in hw.selections)) {
      const inst = hw.instruments[h.instrument_id] || {};
      hw.selections[h.instrument_id] = (inst.risk_score ?? estRisk(inst.daily_return_pct)) >= 3 ? 'put_buy' : 'call_sell';
    }
  }
}

// ── Rendering ────────────────────────────────────────────────────────────────
function _renderInstrumentSelect() {
  renderInstrumentTiles('hw-rec-instrument-select', _hw());
}

function _renderStatus(msg, withRerun) {
  setEl(
    'hw-rec-status',
    `<span class="kpi-sub">${msg}</span>` +
      (withRerun
        ? ` <button onclick="hwRerunAdvisor()" style="margin-left:8px;padding:2px 10px;border:1px solid var(--p03);border-radius:6px;background:transparent;font-family:var(--fm);font-size:11px;cursor:pointer">Re-run</button>`
        : '')
  );
}

// instant=true: cached data on step re-entry — no typewriter replay.
function _renderAdvisor(instant = false) {
  const d = _hw().advisor.data;
  if (!d) {
    haClear();
    setEl('hw-rec-detail', '');
    setEl('hw-rec-note', '');
    return;
  }
  haShowReasoning(d, instant);
  const steps = d.steps || [];
  const hs = steps.find((s) => s.agent === 'HEDGE_ADVISOR') || steps[steps.length - 1];
  const hd = hs?.data || {};
  const id = _hw().instrumentId;
  const sym = CCY_SYMBOL[_hw().instruments[id]?.currency] || '';
  const tile = (label, value, sub, cls = '') =>
    `<div class="kpi" style="flex:1 1 120px;"><div class="kpi-label">${label}</div><div class="kpi-value ${cls}" style="font-size:16px;">${value}</div><div class="kpi-sub">${sub}</div></div>`;
  // Advisor premium = spot × shares × premium % → the instrument's currency (F44 P2: was a fixed symbol)
  const eur = (n) => (n == null ? '—' : (n >= 0 ? '+' : '−') + sym + Math.abs(n).toLocaleString('en-EU', { maximumFractionDigits: 0 }));
  const primary = hd.primary_recommendation || d.recommendation;
  const leg = (name, key, o) => {
    const ok = o && o.strike_label && o.strike_label !== 'n/a';
    const star = primary === key ? '&#9733; ' : '';
    return tile(
      star + name,
      ok ? _esc(o.strike_label) : '—',
      ok ? `${key === 'put_buy' ? 'Cost' : 'Premium'}: ${o.premium_pct != null ? Number(o.premium_pct).toFixed(2) : '—'}% ${eur(o.premium_eur)}${o.premium_px != null ? ` &middot; ${sym}${Number(o.premium_px).toLocaleString('en-IN', { maximumFractionDigits: 2 })}/unit` : ''}${_srcTag(o.source)}` : 'n/a'
    );
  };
  const rec = d.recommendation || 'no_hedge';
  const recLabel = { call_sell: 'CALL SELL', put_buy: 'PUT BUY', no_hedge: 'NO HEDGE' }[rec] || String(rec).toUpperCase();
  setEl(
    'hw-rec-detail',
    [
      tile('Recommendation', _esc(recLabel), 'advisor verdict'),
      tile('Confidence', _esc(d.confidence || '—'), 'advisor confidence'),
      tile('Spot', d.spot_price != null ? sym + Number(d.spot_price).toFixed(2) : '—', _esc(id || '')),
      tile('Data source', _esc(d.data_source || '—'), 'pricing basis'),
      leg('Call sell', 'call_sell', hd.call_sell),
      leg('Put buy', 'put_buy', hd.put_buy),
    ].join('')
  );
  // The long advisor narrative is the typewriter panel (#ha-step-6); only the
  // no-holding caveat goes in the note line.
  setEl('hw-rec-note', _recNote(id));
}

// "Strike & cost" cell for the row's selected strategy. portfolio-hedge prices the PUT leg
// (strike_label / cost_pct / monthly_cost_eur); a covered call is the mirrored OTM strike
// priced with call_sell_cost_pct (same monthly basis), so the cell never shows put numbers
// next to a "Covered call" selection.
// Source tag for a priced cell: Zerodha (live / snapshot) vs a model estimate.
function _srcTag(src) {
  const z = src === 'kite' || src === 'kite_csv' || src === 'zerodha_live' || src === 'zerodha_snapshot';
  const label = src === 'kite_csv' || src === 'zerodha_snapshot' ? 'Zerodha snapshot' : z ? 'Zerodha live' : 'BS est.';
  return ` <span style="opacity:.6;font-size:10px">&middot; ${label}</span>`;
}

function _strikeAndCost(a, strategy, sym = '') {
  // Zerodha's own premium per unit, in the contract currency (INR for India F&O).
  const px = (v) => (v != null && Number.isFinite(Number(v)) ? ` &middot; ${sym}${Number(v).toLocaleString('en-IN', { maximumFractionDigits: 2 })}/unit` : '');
  if (strategy !== 'call_sell') {
    return `${_esc(a.strike_label)} &middot; ${Number(a.cost_pct).toFixed(2)}%${a.monthly_cost_eur != null ? ` (${pSym()}${Number(a.monthly_cost_eur).toFixed(0)})` : ''}${px(a.cost_premium_px)}${_srcTag(a.cost_source)}`;
  }
  const pct = Math.abs(Number(a.strike_pct));
  // Zerodha-priced: the backend returns the real listed call strike; else mirror the put strike.
  let label = a.call_sell_strike_label ? _esc(a.call_sell_strike_label) : `+${pct.toFixed(1)}% OTM`;
  if (!a.call_sell_strike_label) {
    const put = /≈\s*([\d,]+)/.exec(a.strike_label || '');
    if (put && Number.isFinite(pct)) {
      const putK = Number(put[1].replace(/,/g, ''));
      const spot = putK / (1 + Number(a.strike_pct) / 100);   // strike_pct is negative for the put
      if (Number.isFinite(spot) && spot > 0) label += ` ≈ ${Math.round(spot * (1 + pct / 100)).toLocaleString('en-US')}`;
    }
  }
  const c = a.call_sell_cost_pct;
  if (c == null) return `${label} &middot; —`;
  const amt = a.position_eur != null ? ` (${pSym()}${(a.position_eur * c / 100).toFixed(0)})` : '';
  return `${label} &middot; ${Number(c).toFixed(2)}%${amt}${px(a.call_sell_premium_px)}${_srcTag(a.call_sell_source)}`;
}

// The advisor's own recommendation for an instrument: its HEDGE_ADVISOR step data
// (call_sell / put_buy legs: listed strike, premium %, premium amount, per-unit price, source).
function _advisorLegs(data) {
  const steps = data?.steps || [];
  const hs = steps.find((s) => s.agent === 'HEDGE_ADVISOR') || steps[steps.length - 1];
  return hs?.data || null;
}

// "Strike & cost" cell from the advisor's pick for the row's strategy — the same contract the
// advisor tile shows (a real listed strike, premium in the instrument's currency, e.g. INR).
// Returns null until the advisor has answered for this instrument (caller falls back).
function _pickCell(id, strategy) {
  const hw = _hw();
  const pick = id === hw.instrumentId && hw.advisor.data ? hw.advisor.data : hw.advisorPicks[id]?.data;
  const o = _advisorLegs(pick)?.[strategy];
  if (!o || !o.strike_label || o.strike_label === 'n/a') return null;
  const sym = CCY_SYMBOL[hw.instruments[id]?.currency] || '';
  const money = (n) => `${sym}${Math.abs(Number(n)).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`;
  const pct = o.premium_pct != null ? `${Number(o.premium_pct).toFixed(2)}%` : '—';
  const total = o.premium_eur != null ? ` (${money(o.premium_eur)})` : '';
  const unit = o.premium_px != null ? ` &middot; ${sym}${Number(o.premium_px).toLocaleString('en-IN', { maximumFractionDigits: 2 })}/unit` : '';
  return `${_esc(o.strike_label)} &middot; ${pct}${total}${unit}${_srcTag(o.source)}`;
}

// Fetch (cache-keyed) the advisor for every held instrument so each table row shows its pick.
// The advisor's verdict seeds the strategy once per instrument; a user choice is never overridden.
async function _loadAllPicks(force = false) {
  const hw = _hw();
  const ids = (hw.portfolioHoldings || []).map((h) => h.instrument_id).filter((id) => id !== hw.instrumentId);
  await Promise.allSettled(ids.map(async (id) => {
    const nShares = _nSharesFor(id);
    const key = `${id}|${nShares}`;
    if (!force && hw.advisorPicks[id]?.key === key && hw.advisorPicks[id].data) return;
    let url = `/api/v1/experience/fno/hedge-reasoning?instrument=${encodeURIComponent(id)}`;
    if (nShares != null) url += `&n_shares=${nShares}`;
    const data = await apiFetch(url);
    if (!data) return;
    hw.advisorPicks[id] = { key, data };
    if ((data.recommendation === 'put_buy' || data.recommendation === 'call_sell') && !hw.selectionLocked.has(id)) {
      hw.selections[id] = data.recommendation;
    }
  }));
  _renderSelectionTable();
}

function _renderSelectionTable() {
  const hw = _hw();
  const holdings = hw.portfolioHoldings || [];
  const nextBtn = document.getElementById('hw-rec-next-btn');
  if (nextBtn) nextBtn.disabled = !holdings.length;
  if (!holdings.length) {
    setEl('hw-rec-selection-table', _cta());
    return;
  }
  const apiMap = {};
  for (const h of hw.apiHedge?.holdings || []) apiMap[h.instrument_id] = h;
  const body = holdings
    .map((h) => {
      const id = h.instrument_id;
      const a = apiMap[id];
      const type = a
        ? hedgeLabel(a.hedge_type)
        : hedgeLabel(hedgeType(id, hw.instruments[id]?.region, h.allocation_pct));
      const sel = hw.selections[id] || 'put_buy';
      const cost = _pickCell(id, sel) || (a ? _strikeAndCost(a, sel, CCY_SYMBOL[hw.instruments[id]?.currency] || '') : '—');
      const opts = Object.entries(STRATEGY_LABELS)
        .map(([k, v]) => `<option value="${k}" ${k === sel ? 'selected' : ''}>${v}</option>`)
        .join('');
      return `<tr>
        <td>${_esc(id)}</td>
        <td>${type}</td>
        <td><input type="checkbox" ${hw.hedgedIds.includes(id) ? 'checked' : ''} onchange="hwToggleHedged('${id}')"></td>
        <td><select onchange="hwSelectStrategy('${id}', this.value)" style="font-family:var(--fm);font-size:12px;">${opts}</select></td>
        <td>${cost}</td>
      </tr>`;
    })
    .join('');
  setEl(
    'hw-rec-selection-table',
    `<table style="width:100%;font-family:var(--fm);font-size:12px;border-collapse:collapse;">
       <thead><tr style="text-align:left;opacity:.7;">
         <th>Instrument</th><th>Hedge type</th><th>Hedged?</th><th>Strategy</th><th>Strike &amp; cost</th>
       </tr></thead>
       <tbody>${body}</tbody>
     </table>`
  );
}

// ── Advisor fetch (cache-keyed) ──────────────────────────────────────────────
async function _loadAdvisor(force) {
  const hw = _hw();
  const id = hw.instrumentId;
  if (!id) {
    hw.advisor = { key: null, data: null, error: null };
    _renderAdvisor();
    _renderStatus('Select an instrument to run the Hedge Advisor.', false);
    return;
  }
  const nShares = _nSharesFor(id);
  const key = `${id}|${nShares}`;
  if (!force && hw.advisor.key === key && hw.advisor.data) {
    _renderAdvisor(true);
    _renderStatus(`Hedge Advisor (${_esc(hw.advisor.data.data_source)})`, true);
    return;
  }
  const token = ++_recToken;
  _renderStatus('Running Hedge Advisor…', false);
  haClear();
  haShowLoading(true);
  let url = `/api/v1/experience/fno/hedge-reasoning?instrument=${encodeURIComponent(id)}`;
  if (nShares != null) url += `&n_shares=${nShares}`;
  const data = await apiFetch(url);
  if (token !== _recToken || hw.instrumentId !== id) return; // stale response
  if (!data) {
    hw.advisor = { key, data: null, error: 'Hedge Advisor unavailable' };
    _renderAdvisor();
    haShowError('Hedge Advisor unavailable — defaults from portfolio-hedge are shown.');
    _renderStatus('', true);
    return;
  }
  // The advisor's verdict seeds the strategy for the active instrument once per
  // fetch; it never overrides a later user choice.
  if ((data.recommendation === 'put_buy' || data.recommendation === 'call_sell') && !hw.selectionLocked.has(id)) {
    hw.selections[id] = data.recommendation;
  }
  hw.advisor = { key, data, error: null };
  hw.advisorPicks[id] = { key, data };   // keep it for the table row once another instrument is active
  _renderAdvisor(false);
  _renderStatus(`Hedge Advisor (${_esc(data.data_source)})`, true);
  _renderSelectionTable();
}

// ── Step entry ───────────────────────────────────────────────────────────────
export async function loadRecommendationStep() {
  const hw = _hw();
  _renderInstrumentSelect();
  if (!(hw.portfolioHoldings || []).length) {
    haClear();
    setEl('hw-rec-detail', '');
    setEl('hw-rec-note', '');
    _renderStatus('', false);
    _renderSelectionTable();
    return;
  }
  _ensureSelections();
  _renderSelectionTable();
  try {
    const [hedgeRes] = await Promise.allSettled([_fetchPortfolioHedge(), _loadAdvisor(false)]);
    if (hedgeRes.status === 'fulfilled' && hedgeRes.value) hw.apiHedge = hedgeRes.value;
  } catch (e) {
    console.warn('[hedge-workflow] recommendation load failed', e);
  }
  _ensureSelections();
  _renderSelectionTable();
  _loadAllPicks(false);   // fills in the other instruments' advisor picks, then re-renders the table
}

// ── window.hwToggleHedged(id) / hwSelectStrategy(id, strategy) ──────────────
export function hwToggleHedged(id) {
  const hw = _hw();
  const i = hw.hedgedIds.indexOf(id);
  if (i >= 0) hw.hedgedIds.splice(i, 1);
  else hw.hedgedIds.push(id);
  hwMarkDirty();
  _renderSelectionTable();
}

export function hwSelectStrategy(id, strategy) {
  if (!STRATEGY_LABELS[strategy]) return;
  const hw = _hw();
  hw.selections[id] = strategy;
  hw.selectionLocked.add(id);
  hwMarkDirty();
  _renderSelectionTable();
}

// ── window.hwRerunAdvisor() ──────────────────────────────────────────────────
export async function hwRerunAdvisor() {
  await _loadAdvisor(true);
  _renderSelectionTable();
  _loadAllPicks(true);
}
