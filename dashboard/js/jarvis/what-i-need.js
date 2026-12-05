// Jarvis — What I Need (F43 / F45): the OVERALL view.  Every region has its own saved plan (own inflation, risk and
// return assumptions, own currency) and its own instruments; each instrument is measured against its own region's
// plan.  Layout, top to bottom (as the RITA Overview):
//   1. region panels, each with its instruments — yearly target and achieved instead of a bullish/bearish signal.
//      Clicking a held instrument tile selects it; clicking elsewhere in a region panel selects the whole region.
//   2. one monthly chart: expected flow against actual (cumulative %, month ends) — the selected instrument, or
//      every held instrument of the selected region panel
//   3. agent commentary
//   4. each region's plan and bucket details (collapsed)
// Data shaping is in wn-model.js, the chart in wn-plots.js.
import { api } from '../shared/api.js';
import { loadGeography, loadEurRates, toEur, allInstruments } from './regions.js?v=5';
import { t } from './copy.js?v=27';
import { fmtMoney, fmtRate, fmtDate, fmtNum, isNum, locationName } from './format.js?v=3';
import { esc } from './esc.js?v=3';
import { loadPortfolio } from './portfolio.js?v=5';
import {
  LOC_KEYS, buildRegionPlans, heldInstruments, regionModel, monthlyPlot, commentaryText,
} from './wn-model.js?v=5';
import { renderPlots, clearPlots } from './wn-plots.js?v=6';

let _seq = 0;
const $ = id => document.getElementById(id);
// region: the selected region panel (India | US | EU | Other); inst: the selected held instrument id, or null =
// all held instruments of that region.  cards: regionModel() output of the last render.
const S = { region: null, inst: null, cards: [], regions: [], held: [], geoList: [], rates: null };

const _fx = (v, ccy) => toEur(v, ccy, S.rates);

function _setStatus(msg, isError) {
  const el = $('jv-wn-status');
  if (!el) return;
  el.textContent = msg || '';
  el.className = isError ? 'wn-status wn-err' : 'wn-status';
}

// ── 1. regions and instruments ───────────────────────────────────────────────────

const _REGION_KEY = { EU: 'wn.region.eu', India: 'wn.region.india', US: 'wn.region.us', Other: 'wn.region.other' };

function _tileHtml(i) {
  const price = `<div class="kpi-value" style="font-size:13px">${isNum(i.close) ? fmtNum(i.close, 2) : '—'}</div>`;
  const name = `<div class="kpi-label" style="font-size:10px;font-weight:600;line-height:1.3;min-height:2.6em">${esc(i.name)}</div>`;
  if (!i.held) {
    return `<div class="kpi jv-wn-tile-off" style="padding:5px 6px">${name}${price}
      <div class="kpi-delta" style="font-size:10px">${esc(t('wn.region.not_held'))}</div></div>`;
  }
  const cls = !isNum(i.achieved) ? '' : i.atRisk === true ? 'neg' : i.atRisk === false ? 'pos' : '';
  return `<div class="kpi jv-wn-tile-held${S.inst === i.id ? ' sel' : ''}" style="padding:5px 6px" data-inst="${esc(i.id)}" role="button" tabindex="0">${name}${price}
    <div class="kpi-delta" style="font-size:10px">${esc(t('wn.region.target'))} <b>${isNum(i.target) ? fmtRate(i.target) : '—'}</b></div>
    <div class="kpi-delta ${cls}" style="font-size:10px">${esc(t('wn.region.achieved'))} <b>${isNum(i.achieved) ? fmtRate(i.achieved) : '—'}</b></div>
  </div>`;
}

function _renderRegions() {
  const box = $('jv-wn-regions');
  if (!box) return;
  const regions = regionModel(S.geoList, S.held);
  S.cards = regions;
  if (!regions.length) { box.innerHTML = ''; return; }
  // default selection: the first region panel with a held instrument
  if (!regions.some(r => r.region === S.region)) S.region = (regions.find(r => r.tiles.some(x => x.held)) || regions[0]).region;
  box.innerHTML = regions.map(r => `<div class="card jv-wn-region${S.region === r.region && !S.inst ? ' sel' : ''}" data-region="${esc(r.region)}">
    <div class="card-hdr"><span class="card-title">${esc(t(_REGION_KEY[r.region] || 'wn.region.other'))}</span></div>
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(80px,1fr));gap:6px;padding:4px 0">${r.tiles.map(_tileHtml).join('')}</div>
  </div>`).join('');
}

// ── 2. agent commentary (typewriter, as the RITA agent commentary) ───────────────

let _typeTimer = null;
let _typed = '';

function _typewrite(el, text) {
  if (!el) return;
  if (text === _typed && el.textContent === text) return;     // re-typed only when the text changes
  clearInterval(_typeTimer);
  _typed = text;
  el.textContent = '';
  let n = 0;
  _typeTimer = setInterval(() => {
    n += 1;
    el.textContent = text.slice(0, n);
    if (n >= text.length) clearInterval(_typeTimer);
  }, 10);
}

function _renderCommentary() {
  _typewrite($('jv-wn-commentary'), commentaryText({ regions: S.regions, held: S.held, fx: _fx }));
}

// ── 3. the monthly chart: the selected instrument, or all held instruments of the selected region ──

function _renderPlots() {
  const byId = new Map(S.held.map(h => [h.id, h]));
  const inst = S.inst && byId.get(S.inst);
  const card = S.cards.find(r => r.region === S.region);
  const items = inst ? [inst] : (card ? card.tiles.filter(x => x.held).map(x => byId.get(x.id)).filter(Boolean) : []);
  const title = inst ? inst.id : t(_REGION_KEY[S.region] || 'wn.region.other');
  renderPlots(title, monthlyPlot(items));
}

function _select(change) {
  Object.assign(S, change);
  _renderRegions();
  _renderPlots();
}

// ── 4. details: two tables, all regions, each region in its own currency ─────────
//   1. Plan by region — one row per region
//   2. Investment types — one row per region × type: plan amounts and progress since the portfolio save, then
//      one column per month: actual / target (cumulative since the save)

const _BUCKETS = ['idx', 'eq', 'com', 'alt'];
const _dash = '—';
const _rate = v => (isNum(v) ? fmtRate(v) : _dash);
const _money = (v, ccy) => (isNum(v) ? fmtMoney(v, ccy) : _dash);
const _signCls = v => (!isNum(v) ? '' : v < 0 ? 'neg' : v > 0 ? 'pos' : '');

function _statusHtml(atRisk) {
  if (atRisk === true) return `<span class="jv-badge warn">${esc(t('wn.bucket.at_risk'))}</span> <a class="jv-wn-hedge-cta" href="/dashboard/fno.html">${esc(t('wn.bucket.review_hedge'))}</a>`;
  if (atRisk === false) return `<span class="jv-badge ok">${esc(t('wn.bucket.on_pace'))}</span>`;
  return `<span class="jv-muted">${esc(t('wn.bucket.no_data'))}</span>`;
}

const _regionCell = (rp, n) => `<td rowspan="${n}" class="jv-wn-det-region"><b>${esc(locationName(rp.loc))}</b> <span class="jv-muted">${esc(rp.ccy)}</span></td>`;

function _planTable() {
  const rows = S.regions.map(rp => {
    const inp = rp.plan.inputs;
    const r = rp.base.result;
    const ccy = rp.ccy;
    const pts = (r && r.withInvesting && r.withInvesting.points) || [];
    const nowPoint = pts.find(p => p.age === inp.now);
    const planned = nowPoint ? nowPoint.portfolio : null;
    const actual = rp.pf && rp.pf.perf && rp.pf.perf.money ? rp.pf.perf.money.value_now : null;
    const gap = isNum(actual) && isNum(planned) ? actual - planned : null;
    return `<tr>${_regionCell(rp, 1)}
      <td class="num">${_money(r && r.atRet && r.atRet.monthly, ccy)}</td>
      <td class="num">${_money(rp.base.waterfall && rp.base.waterfall.portfolioValue, ccy)}</td>
      <td class="num">${_money(planned, ccy)}</td>
      <td class="num">${_money(actual, ccy)}</td>
      <td class="num ${_signCls(gap)}">${_money(gap, ccy)}</td>
      <td>${rp.plan.updatedAt ? esc(fmtDate(rp.plan.updatedAt)) : _dash} <a href="investgame-app.html">${esc(t('wn.trk.edit'))}</a></td>
    </tr>`;
  }).join('');
  return `<table class="jv-table jv-table-sm"><thead><tr>
      <th>${esc(t('wn.det.col.region'))}</th><th class="num">${esc(t('wn.trk.kpi.need'))}</th>
      <th class="num">${esc(t('wn.trk.kpi.port_ret'))}</th><th class="num">${esc(t('wn.trk.kpi.planned'))}</th>
      <th class="num">${esc(t('wn.trk.kpi.actual'))}</th><th class="num">${esc(t('wn.trk.kpi.track_gap'))}</th>
      <th>${esc(t('wn.det.col.saved'))}</th>
    </tr></thead><tbody>${rows}</tbody></table>`;
}

// one month cell: actual (green on pace / red at risk) / target, both cumulative since the save
function _monthCell(m) {
  if (!m) return `<td class="num">${_dash}</td>`;
  const cls = m.atRisk === true ? 'neg' : m.atRisk === false ? 'pos' : '';
  return `<td class="num"><span class="${cls}">${_rate(m.actual)}</span> <span class="jv-muted">/ ${_rate(m.target)}</span></td>`;
}

function _typesTable() {
  // months: the union of every region × type's month ends (ISO dates sort as text)
  const months = [...new Set(S.regions.flatMap(rp => rp.breakdowns.flatMap(b => (b.monthly || []).map(m => m.month))))].sort();
  const rows = S.regions.map(rp => {
    const inp = rp.plan.inputs;
    const ccy = rp.ccy;
    const assets = new Map((((rp.base.result || {}).assets) || []).map(a => [a.key, a]));
    const bd = new Map(rp.breakdowns.map(b => [b.key, b]));
    return _BUCKETS.map((key, n) => {
      const b = bd.get(key);
      const insts = b ? (b.instruments || []).map(i => `<span class="mono">${esc(i.instrumentId)}</span>`
        + (isNum(i.allocationPct) ? ` <span class="jv-muted">${fmtNum(i.allocationPct, 0)}%</span>` : '')).join(', ') : '';
      const byMonth = new Map(((b && b.monthly) || []).map(m => [m.month, m]));
      return `<tr${n === 0 ? ' class="jv-wn-det-first"' : ''}>${n === 0 ? _regionCell(rp, _BUCKETS.length) : ''}
        <td>${esc(t(`wn.label.${key}`))}</td>
        <td class="num">${isNum(inp[key + 'Monthly']) ? fmtMoney(inp[key + 'Monthly'], ccy) + '/mo' : _dash}</td>
        <td class="num">${_rate(inp[key + 'Rate'])}</td>
        <td class="num">${_money(assets.get(key) && assets.get(key).value, ccy)}</td>
        <td class="num">${_rate(b && b.targetToDate)}</td>
        <td class="num ${_signCls(b && b.ytdReturn)}">${_rate(b && b.ytdReturn)}</td>
        <td class="num ${_signCls(b && b.gap)}">${_rate(b && b.gap)}</td>
        <td>${b ? _statusHtml(b.atRisk) : _dash}</td>
        <td>${insts || _dash}</td>
        ${months.map(mo => _monthCell(byMonth.get(mo))).join('')}
      </tr>`;
    }).join('');
  }).join('');
  // two header rows: the month columns sit under one "Month by month" heading
  const fixed = [
    ['wn.det.col.region', ''], ['wn.det.col.type', ''], ['wn.trk.col.monthly', 'num'], ['wn.trk.col.rate', 'num'],
    ['wn.trk.col.atret', 'num'], ['wn.bucket.col.target_ytd', 'num'], ['wn.bucket.col.actual_ytd', 'num'],
    ['wn.bucket.col.gap', 'num'], ['wn.det.col.status', ''], ['wn.det.col.instruments', ''],
  ];
  const span = months.length ? ' rowspan="2"' : '';
  const head1 = fixed.map(([k, cls]) => `<th${span}${cls ? ` class="${cls}"` : ''}>${esc(t(k))}</th>`).join('')
    + (months.length ? `<th colspan="${months.length}" class="jv-wn-det-months">${esc(t('wn.det.months'))}</th>` : '');
  const head2 = months.length ? `<tr>${months.map(mo => `<th class="num">${esc(fmtDate(mo))}</th>`).join('')}</tr>` : '';
  return `<table class="jv-table jv-table-sm"><thead><tr>${head1}</tr>${head2}</thead><tbody>${rows}</tbody></table>`;
}

function _renderDetails() {
  const box = $('jv-wn-details-body');
  if (!box) return;
  const block = (titleKey, body) => `<div class="jv-wn-det-title">${esc(t(titleKey))}</div><div class="jv-wn-det-scroll">${body}</div>`;
  box.innerHTML = block('wn.det.plan', _planTable()) + block('wn.det.types', _typesTable());
}

// ── load ─────────────────────────────────────────────────────────────────────────

function _renderAll() {
  _renderRegions();
  _renderPlots();
  _renderCommentary();
  _renderDetails();
}

export async function loadWhatINeed() {
  // Overall view: not tied to the sidebar location.  Each region has its own saved plan; all of them are loaded.
  const seq = ++_seq;
  _setStatus(t('wn.loading'), false);
  const noPlan = $('jv-wn-no-plan');
  const content = $('jv-wn-content');

  try {
    const [planList, geo, rates] = await Promise.all([
      Promise.all(LOC_KEYS.map(l => api(`/api/v1/experience/jarvis/retirement-plan?location=${encodeURIComponent(l)}`).catch(() => null))),
      loadGeography().catch(() => null),       // region / name / price / period returns; the page degrades without it
      loadEurRates().catch(() => null),        // to add the regions together in EUR
    ]);
    if (seq !== _seq) return;

    const plans = {};
    LOC_KEYS.forEach((l, i) => { plans[l] = planList[i]; });
    const saved = LOC_KEYS.filter(l => plans[l] && plans[l].plan && plans[l].plan.saved);

    if (!saved.length) {
      _setStatus('', false);
      clearPlots();
      if (noPlan) noPlan.hidden = false;
      if (content) content.hidden = true;
      return;
    }

    // each saved plan is calculated on its own, and each region's portfolio is read, in parallel
    const [calcList, pfList] = await Promise.all([
      Promise.all(saved.map(l => api('/api/v1/experience/jarvis/retirement-plan/calculate', 'POST', {
        inputs: plans[l].plan.inputs, scenarios: ['base'],
        spread: plans[l].scenarioSpread || { pessimistic: -0.02, optimistic: 0.02 }, discount_rate: null,
      }).then(d => d.scenarios.base).catch(() => null))),
      Promise.all(saved.map(l => loadPortfolio(l).catch(() => null))),
    ]);
    if (seq !== _seq) return;

    const calcs = {};
    const pfs = {};
    saved.forEach((l, i) => { calcs[l] = calcList[i]; pfs[l] = pfList[i]; });

    S.rates = rates;
    S.regions = buildRegionPlans(plans, calcs, pfs);
    S.held = heldInstruments(plans);
    S.geoList = allInstruments(geo);
    if (S.inst && !S.held.some(h => h.id === S.inst)) S.inst = null;
    if (!S.regions.length) throw new Error(t('wn.err.load', { message: '' }));
    if (noPlan) noPlan.hidden = true;
    if (content) content.hidden = false;
    _renderAll();
    _setStatus('', false);
  } catch (e) {
    if (seq !== _seq) return;
    _setStatus(e.message || t('wn.err.load', { message: '' }), true);
  }
}

export function initWhatINeed() {
  $('jv-wn-refresh')?.addEventListener('click', () => loadWhatINeed());
  // region panels: a held instrument tile selects that instrument (again: back to its region);
  // anywhere else in a panel selects the whole region
  const onRegions = e => {
    const card = e.target.closest('.jv-wn-region[data-region]');
    if (!card || !S.regions.length) return;
    const tile = e.target.closest('.jv-wn-tile-held[data-inst]');
    if (tile && tile.dataset.inst !== S.inst) _select({ region: card.dataset.region, inst: tile.dataset.inst });
    else if (tile || S.region !== card.dataset.region || S.inst) _select({ region: card.dataset.region, inst: null });
  };
  $('jv-wn-regions')?.addEventListener('click', onRegions);
  $('jv-wn-regions')?.addEventListener('keydown', e => {
    if ((e.key === 'Enter' || e.key === ' ') && e.target.closest('[data-inst]')) { e.preventDefault(); onRegions(e); }
  });
}
