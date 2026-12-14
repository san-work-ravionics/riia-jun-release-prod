// ── Unified FnO Hedge Workflow — shell + Exposure step (F39 Phase 2/3) ───────
//
// Shell: 4-step stepper (#hw-stepper → #hw-step-exposure/recommendation/whatif/save).
// Exposure is built here; Recommendation / What-if / Save live in
// hedge-workflow-recommendation.js / -whatif.js / -save.js (Phase 3) and are loaded
// on step entry by hwGoToStep().
//
// Exposure = "Latest Price View": net Greeks + monthly 1/2/3 sigma risk tiles on one
// row, a summary line, and the shared monthly candle / MoM charts (hedge-charts.js, same
// equity-hedge-scenarios source as the old Equity Hedge page) with monthly sigma bands.
// The old holdings table was removed (no decision value); "how the hedge helps" is
// shown on the Save step.
//
// Exposure reuses 3 existing read-only sources (same "parallel fetch, partial
// fallback" pattern as my-portfolio.js) — user-portfolio, portfolio-analytics,
// geography-overview — plus the kite-live endpoint for a best-effort live
// quote/lot-size overlay. The saved hedge plan (hedge-plan GET) is read once per
// section entry by loadHedgeWorkflow() for last_step / coverage / hedged ids.
// All calls run via Promise.allSettled; a failed/slow source degrades only its
// own piece of the UI (inline "—"/badge) — it never blanks the whole step.
//
// No-flash rule (binding, not left to judgment): liveData is never cleared
// before a new kite-live fetch resolves — the previous value stays rendered
// until the new one replaces it in place.
//
// Refresh strategy: on step entry, no polling. hwRefreshStep() re-runs the current
// step on demand.

import { api, apiFetch } from './api.js';
import { setEl } from '../shared/utils.js';
import { CCY_SYMBOL, REGION_CCY, pSym, portfolioCurrency, portfolioTotal, holdingCash, setPortfolioCurrency, getPortfolioCurrency } from '../shared/portfolio-currency.js';
import { preloadFx, fxForInstrument, fxQuotesFor } from '../shared/fx.js';
import { state } from './state.js';
import { renderInstrumentTiles } from './hedge-instrument-tiles.js';
import { computeNShares, monthlySigma, sigmaLevels, portfolioVolPct, buildVolMap } from './hedge-calc.js';
import { renderMonthlyChange } from './hedge-charts.js';
import { loadPositionValue, renderPositionValue } from './hedge-position-value.js';
import { loadRecommendationStep } from './hedge-workflow-recommendation.js';
import { loadWhatIfStep } from './hedge-workflow-whatif.js';
import { loadSaveStep, hwScheduleSave, authHeaders as _authHeaders } from './hedge-workflow-save.js';

const STEPS = ['exposure', 'recommendation', 'whatif', 'save'];
const STEP_LABELS = {
  exposure: '1. Exposure',
  recommendation: '2. Recommendation',
  whatif: '3. What-if',
  save: '4. Save',
};

function _fmt(v, d = 2) {
  return v == null || v === '' ? '—' : parseFloat(v).toFixed(d);
}

// ── Persistent shell (#hw-stepper) ───────────────────────────────────────────
function _renderStepper() {
  const current = state.hedgeWorkflow.step;
  const reached = state.hedgeWorkflow.reached;
  const html = STEPS.map((step) => {
    let cls = 'hw-step hw-step--pending';
    if (step === current) cls = 'hw-step hw-step--active';
    else if (reached.has(step)) cls = 'hw-step hw-step--reached';
    return `<span class="${cls}" onclick="hwGoToStep('${step}')" style="cursor:pointer;padding:4px 10px;font-family:var(--fm);font-size:11px;font-weight:600;">${STEP_LABELS[step]}</span>`;
  }).join('<span style="opacity:.4;">&raquo;</span>');
  setEl('hw-stepper', html);
}

function _showStepPanel(step) {
  STEPS.forEach((s) => {
    const el = document.getElementById(`hw-step-${s}`);
    if (el) el.style.display = s === step ? '' : 'none';
  });
}

// ── Exposure data guard ─────────────────────────────────────────────────────
// Steps 2-4 depend on holdings/instruments loaded by the Exposure loader, so any
// step entry (including a restore straight to whatif/save) awaits this first.
export async function ensureExposure() {
  if (state.hedgeWorkflow.exposureLoadedAt == null) await _loadExposure();
}

// First visit with no saved plan: every holding starts hedged. With a saved plan
// the stored hedged_ids are respected, even if empty.
function _applyHedgedDefault() {
  const hw = state.hedgeWorkflow;
  if (!hw.savedPlan && !hw.hedgedDefaulted && hw.portfolioHoldings.length) {
    hw.hedgedIds = hw.portfolioHoldings.map((h) => h.instrument_id);
    hw.hedgedDefaulted = true;
  }
}

let _navToken = 0;

// ── window.hwGoToStep(step, persist = true) ─────────────────────────────────
// persist=false is used by the restore path so reloading never rewrites last_step.
export async function hwGoToStep(step, persist = true) {
  const target = STEPS.includes(step) ? step : 'exposure';
  const hw = state.hedgeWorkflow;
  hw.step = target;
  hw.reached.add(target);
  _renderStepper();
  _showStepPanel(target);
  const token = ++_navToken;
  try {
    if (target === 'exposure') await _loadExposure();
    else await ensureExposure();
    if (token !== _navToken) return; // user navigated elsewhere meanwhile
    _applyHedgedDefault();
    // F40: navigation alone never PUTs — only an unsaved user change (hw.dirty) autosaves.
    if (persist && hw.dirty) hwScheduleSave();
    if (target === 'recommendation') await loadRecommendationStep();
    else if (target === 'whatif') await loadWhatIfStep();
    else if (target === 'save') await loadSaveStep();
  } catch (e) {
    console.warn('[hedge-workflow] step load failed', target, e);
  }
}

// ── window.hwRefreshStep() — manual refresh of the current step ─────────────
export function hwRefreshStep() {
  state.hedgeWorkflow.positionValue = {}; // refetch position value on manual refresh
  return hwGoToStep(state.hedgeWorkflow.step, false);
}

// ── window.hwSelectPortfolio() — Exposure-step Greeks scope = whole portfolio ──
// Scope only: instrumentId (charts, recommendation, what-if) is left untouched.
export function hwSelectPortfolio() {
  state.hedgeWorkflow.exposureScope = 'PORTFOLIO';
  _renderInstrumentSelect();
  _renderGreeksKpis();
}

// ── window.hwSelectInstrument(id) ────────────────────────────────────────────
// Explicit user pick from knownInstruments[] — never a side-effecting call to
// /api/v1/instrument/select (Edge Case 4; also removes the inherited
// setUnderlying() bug's call site for this step, per the core design).
export function hwSelectInstrument(id) {
  state.hedgeWorkflow.instrumentId = id;
  state.hedgeWorkflow.exposureScope = id;
  _renderInstrumentSelect();
  _renderGreeksKpis();
  const step = state.hedgeWorkflow.step;
  // What-if fetches kite-live itself (with the chosen hedge's strike); avoid a duplicate.
  if (step !== 'whatif') _fetchLiveData(id);
  if (step === 'exposure') _renderChallenge();
  if (step === 'recommendation') loadRecommendationStep();
  else if (step === 'whatif') loadWhatIfStep();
}

// ── Exposure step — hedge quality banner (#hw-exp-hqs-banner) ───────────────
function _renderHqsBanner() {
  const positions = state.hedgeWorkflow.hedgeQuality.positions || [];
  if (positions.length === 0) {
    setEl(
      'hw-exp-hqs-banner',
      `<div class="kpi-sub">No exposure yet — build a portfolio to see your Hedge Quality Score.</div>
       <button onclick="document.querySelector('.nav-item[data-page=\\'equity-scenarios\\']')?.click()"
         style="margin-top:8px;padding:6px 16px;border:none;border-radius:6px;background:var(--p03);color:#fff;font-family:var(--fm);font-size:12px;font-weight:600;cursor:pointer">
         Go to Portfolio Builder
       </button>`
    );
    return;
  }
  const avgHqs = Math.round(positions.reduce((s, p) => s + (p.hqs || 0), 0) / positions.length);
  const hedgedCount = positions.filter((p) => p.hedged).length;
  setEl(
    'hw-exp-hqs-banner',
    `<div class="kpi-val">Hedge Quality Score: ${avgHqs}</div>
     <div class="kpi-sub">${hedgedCount}/${positions.length} positions hedged</div>`
  );
}

// ── Exposure step — instrument tiles (#hw-exp-instrument-select) ───────────
function _renderInstrumentSelect() {
  renderInstrumentTiles('hw-exp-instrument-select', state.hedgeWorkflow, true);
  // Keep the other step's panel in sync (both are rendered from the same state).
  renderInstrumentTiles('hw-rec-instrument-select', state.hedgeWorkflow);
}

// ── Exposure step — net Greeks KPIs (#hw-exp-greeks-kpis) ──────────────────
// Scope 'PORTFOLIO' → net portfolio Greeks; otherwise the selected instrument's own
// per-holding Greeks (greeks[] item; theta = net_theta_eur_day, matching the net sum).
function _renderGreeksKpis() {
  const hw = state.hedgeWorkflow;
  const scope = hw.exposureScope || 'PORTFOLIO';
  let g = hw.netGreeks || {};
  let label = 'Portfolio';
  if (scope !== 'PORTFOLIO') {
    const it = (hw.greeks || []).find((x) => String(x.und).toUpperCase() === String(scope).toUpperCase());
    label = scope;
    g = it ? { delta: it.delta, gamma: it.gamma, theta: it.net_theta_eur_day, vega: it.vega } : {};
  }
  setEl(
    'hw-exp-greeks-kpis',
    `<div class="kpi"><div class="kpi-label">Delta · ${_esc(label)}</div><div class="kpi-value">${_fmt(g.delta)}</div></div>
     <div class="kpi"><div class="kpi-label">Gamma</div><div class="kpi-value">${_fmt(g.gamma)}</div></div>
     <div class="kpi"><div class="kpi-label">Theta</div><div class="kpi-value">${_fmt(g.theta)}</div></div>
     <div class="kpi"><div class="kpi-label">Vega</div><div class="kpi-value">${_fmt(g.vega)}</div></div>`
  );
}

// ── Exposure step — current challenge (monthly σ tiles, summary, charts) ───
// Monthly σ = ann_vol_pct / 100 / sqrt(12) (hedge-calc.js monthlySigma). The Risk page's
// std-dev table is untouched; this is the monthly counterpart for the selected instrument.
const _CCY_SYMBOL = CCY_SYMBOL;   // per-instrument symbols
let _candleChart = null;
let _changeChart = null;
let _histToken = 0;

function _esc(v) {
  return String(v ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function _sym(id) {
  const hw = state.hedgeWorkflow;
  const pos = (hw.positions || []).find((p) => p.und === id);
  return _CCY_SYMBOL[hw.instruments[id]?.currency || pos?.currency] || '';
}

function _price(id) {
  const hw = state.hedgeWorkflow;
  const close = hw.instruments[id]?.close;
  if (close != null) return parseFloat(close);
  const pos = (hw.positions || []).find((p) => p.und === id);
  const v = pos?.ltp ?? pos?.avg;
  return v != null ? parseFloat(v) : null;
}

function _fmtNum(v, d = 2) {
  return v == null || Number.isNaN(Number(v)) ? '—' : Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
}

// Portfolio-level amount in the portfolio currency (F44 P2)
function _eur(v) {
  return v == null || Number.isNaN(Number(v)) ? '—' : pSym() + Number(v).toLocaleString('en-US', { maximumFractionDigits: 0 });
}

function _volFor(id) {
  const hw = state.hedgeWorkflow;
  return buildVolMap(hw.positions, hw.greeks, hw.apiHedge)[id] ?? null;
}

function _portfolioVolPct() {
  const hw = state.hedgeWorkflow;
  return portfolioVolPct(hw.greeks, hw.portfolioHoldings, buildVolMap(hw.positions, hw.greeks, hw.apiHedge));
}

function _renderSigmaKpis() {
  const hw = state.hedgeWorkflow;
  const id = hw.instrumentId;
  const lv = id ? sigmaLevels(_price(id), _volFor(id)) : null;
  if (!lv) {
    setEl('hw-exp-sigma-kpis', `<div class="kpi"><div class="kpi-label">Monthly 1σ / 2σ / 3σ</div><div class="kpi-value">—</div><div class="kpi-sub">no volatility for ${_esc(id || 'instrument')}</div></div>`);
    return;
  }
  const sym = _sym(id);
  setEl(
    'hw-exp-sigma-kpis',
    lv.map((l) => `<div class="kpi"><div class="kpi-label">Monthly −${l.k}σ</div>
      <div class="kpi-value neg">${l.downPct.toFixed(1)}%</div>
      <div class="kpi-sub">${l.down != null ? sym + _fmtNum(l.down) : '—'}</div></div>`).join('')
  );
}

// Latest Price View panels (same .kpi tile style as the Greeks / σ tiles): last price,
// portfolio monthly 1σ/2σ/3σ amounts (portfolio currency) and quarterly VaR (only when portfolio-hedge is loaded).
function _tile(label, value, sub, cls = '') {
  return `<div class="kpi"><div class="kpi-label">${label}</div><div class="kpi-value ${cls}">${value}</div><div class="kpi-sub">${sub}</div></div>`;
}

function _renderChallengeSummary() {
  const hw = state.hedgeWorkflow;
  const id = hw.instrumentId;
  if (!id) { setEl('hw-exp-latest-view', _tile('Latest Price View', '—', 'no exposure yet')); return; }
  const tiles = [];
  const hist = hw.priceHistory[id];
  const last = hist ? hist.daily[hist.daily.length - 1].price : _price(id);
  const sym = _sym(id) || (hist ? (_CCY_SYMBOL[hist.currency] || '') : '');
  tiles.push(_tile('Latest Price View', last != null ? sym + _fmtNum(last) : '—', `${_esc(id)} last close`));
  // Portfolio-level σ tiles sit in the top row beside the Hedge Quality Score.
  const sP = monthlySigma(_portfolioVolPct());
  const tv = hw.totalValueEur;
  setEl('hw-exp-port-sigma', sP == null ? '' : [1, 2, 3].map((k) =>
    _tile(`Portfolio monthly −${k}σ`, tv != null ? '−' + _eur(tv * sP * k) : `−${(sP * k * 100).toFixed(1)}%`, tv != null ? `−${(sP * k * 100).toFixed(1)}% of ${_eur(tv)}` : 'of portfolio', 'neg')
  ).join(''));
  const a = (hw.apiHedge?.holdings || []).find((h) => h.instrument_id === id);
  if (a && a.quarterly_var_pct != null) {
    tiles.push(_tile('Quarterly VaR', `${Number(a.quarterly_var_pct).toFixed(1)}%`, a.quarterly_var_eur != null ? _eur(a.quarterly_var_eur) : '—', 'neg'));
  }
  setEl('hw-exp-latest-view', tiles.join(''));
}

function _rollingDateRange() {
  const end = new Date();
  const start = new Date();
  start.setFullYear(start.getFullYear() - 1);
  return { start: start.toISOString().slice(0, 10), end: end.toISOString().slice(0, 10) };
}

// Same endpoint + inputs as the old Equity Hedge page (equity-hedge-scenarios, 1y range,
// n_shares via computeNShares, ann_vol_pct from positions). Only portfolio.daily is used;
// an instrument without an equity holding passes n_shares = 1 (price series is share-count
// independent).
async function _fetchHistory(id) {
  const hw = state.hedgeWorkflow;
  if (hw.priceHistory[id]) return hw.priceHistory[id];
  const h = (hw.portfolioHoldings || []).find((x) => x.instrument_id === id);
  // A holding whose share count cannot be derived (FX rate missing) still passes 1: only the
  // price series is read here, and no share count is shown (review #2: no invented count).
  const nShares = (h ? computeNShares(h, hw.instruments[id], hw.totalValueEur, fxForInstrument(getPortfolioCurrency(), hw.instruments[id])) : null) ?? 1;
  const { start, end } = _rollingDateRange();
  const volPos = (hw.positions || []).find((p) => p.und === id && p.ann_vol_pct != null);
  const body = { instrument: id, n_shares: nShares, start_date: start, end_date: end };
  if (volPos) body.ann_vol_pct = parseFloat(volPos.ann_vol_pct);
  try {
    const res = await api('/api/v1/portfolio/equity-hedge-scenarios', 'POST', body);
    const daily = res?.portfolio?.daily;
    if (Array.isArray(daily) && daily.length > 1) {
      hw.priceHistory[id] = { daily, currency: res.portfolio.currency || null, holding: !!h };
      return hw.priceHistory[id];
    }
  } catch (e) {
    console.warn('[hedge-workflow] price history failed', id, e);
  }
  return null;
}

// MoM price-change chart (stays on PRICE); the candle card is the F40 position-value chart.
function _drawChangeChart(id, hist) {
  _changeChart = renderMonthlyChange('hw-exp-change-chart', hist.daily, {
    prev: _changeChart, sigmaOnly: true, titleId: 'hw-exp-change-title', title: `Monthly Price Change — ${id}`,
  });
  _renderChallengeSummary(); // last-price tile needs the price series
}

async function _renderChallengeCharts() {
  const hw = state.hedgeWorkflow;
  const id = hw.instrumentId;
  const token = ++_histToken;
  if (!id) return;
  const vol = _volFor(id);
  const pvCached = hw.positionValue?.[`${id}|${vol != null && vol > 0 ? Number(vol).toFixed(4) : ''}`];
  if (!pvCached) {
    _candleChart = renderPositionValue(id, { instrument_id: id, status: 'loading', message: `Loading ${id} position value…` }, _candleChart);
  }
  const [pvRes, histRes] = await Promise.allSettled([loadPositionValue(id, vol), _fetchHistory(id)]);
  if (token !== _histToken || hw.instrumentId !== id) return; // user moved on
  if (pvRes.status === 'fulfilled') {
    _candleChart = renderPositionValue(id, pvRes.value, _candleChart);
  } else {
    console.warn('[hedge-workflow] position value failed', id, pvRes.reason);
    _candleChart = renderPositionValue(id, { instrument_id: id, status: 'error', message: `Position value unavailable for ${id}.` }, _candleChart);
  }
  const hist = histRes.status === 'fulfilled' ? histRes.value : null;
  if (!hist) {
    _changeChart = renderMonthlyChange('hw-exp-change-chart', [], { prev: _changeChart });
    _renderChallengeSummary();
    return;
  }
  _drawChangeChart(id, hist);
}

// ── Exposure step — loss commentary (typewriter, RITA agent-commentary style) ──
// Plain-language downside for the selected instrument and the whole portfolio, from the
// same monthly σ numbers as the tiles. Re-typed only when the text changes.
let _twToken = 0;
let _commentaryText = null;

function _typewrite(text, speed = 10) {
  const box = document.getElementById('hw-exp-commentary-box');
  const titleEl = document.getElementById('hw-exp-commentary-title');
  const textEl = document.getElementById('hw-exp-commentary-text');
  if (!box || !titleEl || !textEl) return;
  if (!text) { _twToken += 1; _commentaryText = null; box.style.display = 'none'; return; }
  if (text === _commentaryText) return;
  _commentaryText = text;
  box.style.display = '';
  titleEl.textContent = 'Agent Commentary';
  textEl.textContent = '';
  const my = ++_twToken;
  let i = 0;
  (function step() {
    if (_twToken !== my) return; // cancelled by a newer call
    if (i < text.length) { textEl.textContent += text[i]; i += 1; setTimeout(step, speed); }
  })();
}

function _renderCommentary() {
  const hw = state.hedgeWorkflow;
  const id = hw.instrumentId;
  const tv = hw.totalValueEur;
  const parts = [];
  const lv = id ? sigmaLevels(_price(id), _volFor(id)) : null;
  if (lv) {
    const g = (hw.greeks || []).find((x) => String(x.und).toUpperCase() === String(id).toUpperCase());
    const posEur = g && tv != null ? (g.allocation_pct / 100) * tv : null;
    let t = `${id}: in a typical bad month (−1σ) it can fall about ${Math.abs(lv[0].downPct).toFixed(1)}%, and in a severe one (−2σ) about ${Math.abs(lv[1].downPct).toFixed(1)}%`;
    if (posEur != null) t += `, which on your ${_eur(posEur)} position is roughly ${_eur(posEur * Math.abs(lv[0].downPct) / 100)} to ${_eur(posEur * Math.abs(lv[1].downPct) / 100)} of loss`;
    parts.push(t + '.');
  }
  const sP = monthlySigma(_portfolioVolPct());
  if (sP != null) {
    let t = `Portfolio: a −1σ month costs about ${(sP * 100).toFixed(1)}%`;
    if (tv != null) t += ` (${_eur(tv * sP)})`;
    t += `, −2σ about ${(sP * 200).toFixed(1)}%`;
    if (tv != null) t += ` (${_eur(tv * sP * 2)})`;
    t += ', and −3σ about ' + (sP * 300).toFixed(1) + '%';
    if (tv != null) t += ` (${_eur(tv * sP * 3)})`;
    parts.push(t + ' before any hedge.');
  }
  _typewrite(parts.join(' '));
}

function _renderChallenge() {
  _renderSigmaKpis();
  _renderChallengeSummary();
  _renderCommentary();
  return _renderChallengeCharts();
}

function _renderExposureFromState() {
  _renderHqsBanner();
  _renderInstrumentSelect();
  _renderGreeksKpis();
  _renderChallenge();
}

// ── kite-live fetch (addendum) — no-flash rule ──────────────────────────────
async function _fetchLiveData(instrumentId) {
  if (!instrumentId) return;
  // Binding no-flash rule: do NOT clear/reset state.hedgeWorkflow.liveData
  // before this resolves. On failure (data === null) the previous value is
  // left untouched below — that omission IS the no-flash behavior, not a bug.
  const data = await apiFetch(
    `/api/v1/experience/fno/kite-live?instrument_id=${encodeURIComponent(instrumentId)}`,
    { headers: _authHeaders() }
  );
  if (data) {
    state.hedgeWorkflow.liveData = {
      available: data.available,
      source: data.source,
      lotSize: data.lot_size,
      quote: data.quote,
      margin: data.margin,
      fetchedAt: data.fetched_at,
      instrumentId,
    };
  }
}

// ── "Market data refreshed to …" label (top of the page) ─────────────────────
// Date of the latest close per instrument (geography-overview as_of, i.e. market_data_cache).
// The headline is the newest date among the portfolio's instruments (all instruments when there are
// none); any portfolio instrument behind it is named with its own date.
function _fmtDay(iso) {
  return new Date(iso + 'T00:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
}

function _renderDataAsOf() {
  const hw = state.hedgeWorkflow;
  const ids = hw.knownInstruments.length ? hw.knownInstruments : Object.keys(hw.instruments);
  const dated = ids.map((id) => [id, hw.instruments[id]?.as_of]).filter(([, d]) => d);
  if (!dated.length) { setEl('hw-data-asof', 'Market data refreshed to: unknown'); return; }
  const latest = dated.reduce((m, [, d]) => (d > m ? d : m), '');
  const behind = dated.filter(([, d]) => d < latest).map(([id, d]) => `${_esc(id)} to ${_fmtDay(d)}`);
  setEl('hw-data-asof', `Market data refreshed to <b>${_fmtDay(latest)}</b>`
    + (behind.length ? ` · <span style="color:#d97706">behind: ${behind.join(', ')}</span>` : ''));
}

// ── Main Exposure loader ─────────────────────────────────────────────────────
async function _loadExposure() {
  const headers = _authHeaders();
  state.hedgeWorkflow.positionValue = {}; // full reload: drop cached position-value items

  const [portfolioRes, analyticsRes, geoRes] = await Promise.allSettled([
    api('/api/v1/experience/user-portfolio?all_locations=true').catch(() => null),
    apiFetch('/api/v1/experience/fno/portfolio-analytics?mode=real', { headers }),
    apiFetch('/api/v1/experience/rita/geography-overview', {}),
  ]);

  const portfolio = portfolioRes.status === 'fulfilled' ? portfolioRes.value : null;
  const analytics = analyticsRes.status === 'fulfilled' ? analyticsRes.value : null;
  const geo = geoRes.status === 'fulfilled' ? geoRes.value : null;

  // instMap: instrument_id -> full geography instrument + region (close price for the
  // equity market-value calc here; risk/return/region for the Phase 3 steps).
  const instMap = {};
  if (geo?.regions) {
    for (const reg of geo.regions) {
      for (const inst of reg.instruments ?? []) {
        instMap[inst.id] = { ...inst, region: reg.region };
      }
    }
  }

  const equityHoldings = portfolio?.holdings || [];
  // F44 P2: total + cash in the portfolio currency (legacy rows: the EUR fields)
  const totalValueEur = portfolioTotal(portfolio);
  setPortfolioCurrency(portfolioCurrency(portfolio));
  await preloadFx(getPortfolioCurrency(), fxQuotesFor(Object.values(instMap), Object.values(REGION_CCY)));

  const optionPositions = analytics?.positions || [];
  const greeksList = analytics?.greeks || [];

  state.hedgeWorkflow.portfolioHoldings = equityHoldings;
  state.hedgeWorkflow.instruments = instMap;
  state.hedgeWorkflow.totalValueEur = totalValueEur;
  state.hedgeWorkflow.greeks = greeksList;
  state.hedgeWorkflow.positions = optionPositions;
  state.hedgeWorkflow.cashEur = equityHoldings.reduce((s, h) => s + (holdingCash(h) || 0), 0) || null;

  state.hedgeWorkflow.knownInstruments = [
    ...new Set([
      ...equityHoldings.map((h) => h.instrument_id),
      ...optionPositions.map((p) => p.und),
    ].filter(Boolean)),
  ];
  if (!state.hedgeWorkflow.instrumentId && state.hedgeWorkflow.knownInstruments.length > 0) {
    state.hedgeWorkflow.instrumentId = state.hedgeWorkflow.knownInstruments[0];
  }

  // NetGreeksSchema carries delta/theta/vega only — gamma is aggregated here
  // from the per-position greeks list (GreekItemSchema.gamma) as a reasonable
  // composite for the 4-KPI wireframe layout.
  const netGreeks = analytics?.net_greeks || {};
  state.hedgeWorkflow.netGreeks = {
    delta: netGreeks.delta ?? null,
    gamma: greeksList.length ? greeksList.reduce((s, g) => s + (g.gamma || 0), 0) : null,
    theta: netGreeks.theta ?? null,
    vega: netGreeks.vega ?? null,
  };

  state.hedgeWorkflow.hedgeQuality = {
    positions: analytics?.hedge_quality?.positions || [],
  };

  state.hedgeWorkflow.exposureLoadedAt = Date.now();

  _renderDataAsOf();
  _renderExposureFromState();

  if (state.hedgeWorkflow.instrumentId) {
    _fetchLiveData(state.hedgeWorkflow.instrumentId);
  }
}

// ── window.loadHedgeWorkflow(stepOverride) — section-loader entry point ────
// stepOverride (alias deep-links from nav.js / main.js) wins over the saved
// last_step. The step is entered exactly once, after the hedge plan has resolved,
// so an alias can never be overridden by a late-arriving plan (Phase 2 race).
export async function loadHedgeWorkflow(stepOverride) {
  const hw = state.hedgeWorkflow;
  let step = 'exposure';
  try {
    // hedge-plan GET returns null with HTTP 200 when no plan exists (or a 404, caught to
    // null) — both mean "no saved plan": default silently. api(): 401 → ensureDevToken(true)
    // → retry once (F44 P2 review #7).
    const plan = await api('/api/v1/experience/fno/hedge-plan').catch(() => null);
    if (plan && !hw.dirty) {
      hw.savedPlan = plan;
      hw.coverage = plan.coverage ?? 50;
      hw.scenarioTab = plan.scenario_tab || 'pp';
      hw.hedgedIds = plan.hedged_ids ?? [];
      if (plan.selections && typeof plan.selections === 'object') {
        hw.selections = { ...plan.selections };
        hw.selectionLocked = new Set(Object.keys(plan.selections));
      }
      hw.duration = '1y';
      hw.hedgedDefaulted = true;
    }
    if (STEPS.includes(stepOverride)) step = stepOverride;
    // Always open on Exposure (user decision 2026-12-14): the saved plan's last_step is no
    // longer used to pick the opening step; only an explicit deep-link override changes it.
  } catch (e) {
    console.warn('[hedge-workflow] load failed', e);
  }
  await hwGoToStep(step, false);
}
