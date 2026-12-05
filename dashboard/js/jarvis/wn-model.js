// Jarvis — What I Need: pure data shaping (no DOM, no fetch).  The page is the OVERALL view: every region has
// its own saved plan (its own inflation, risk and return assumptions, in its own currency) and its own
// instruments; each held instrument is measured against its own region's plan.
import { fmtMoney, isNum, locationName } from './format.js?v=3';
import { t } from './copy.js?v=27';

export const LOC_KEYS = ['europe', 'india', 'us'];
const REGION_ORDER = ['India', 'US', 'EU', 'Other'];      // as the RITA Overview

const _id = v => String(v).toUpperCase();

// ── the regions that have a saved plan ───────────────────────────────────────────

// plans / calcs / pfs: keyed by location.  plans[loc] = A7 response, calcs[loc] = calculate `base` scenario,
// pfs[loc] = A5 portfolio.  A region without a saved plan (or whose calculation failed) is not included.
export function buildRegionPlans(plans, calcs, pfs) {
  return LOC_KEYS
    .filter(l => plans[l] && plans[l].plan && plans[l].plan.saved && calcs[l] && calcs[l].result)
    .map(loc => {
      const p = plans[loc];
      const pf = (pfs && pfs[loc]) || null;
      return {
        loc, plan: p.plan, breakdowns: p.bucketBreakdown || [], base: calcs[loc], pf,
        ccy: p.plan.currency || (pf && pf.currency) || 'EUR',                  // the plan's amounts
      };
    });
}

// ── held instruments (all regions) ───────────────────────────────────────────────

// One row per held instrument, each carrying ITS REGION'S bucket target (that region's plan).  targetRate / ytd
// are fractions.  monthly = the instrument's month-end rows from the plan response (bucketBreakdown[].instruments[]
// .monthly: cumulative actual vs the bucket rate pro-rated to that month end).  An instrument held in two regions
// is listed once (first region wins).
export function heldInstruments(plans) {
  const out = [];
  const seen = new Set();
  for (const loc of LOC_KEYS) {
    const p = plans && plans[loc];
    if (!p || !p.plan || !p.plan.saved) continue;
    for (const b of p.bucketBreakdown || []) {
      for (const h of b.instruments || []) {
        const id = _id(h.instrumentId);
        if (seen.has(id)) continue;
        seen.add(id);
        out.push({
          id, loc, bucket: b.key, targetRate: b.targetRate, atRisk: b.atRisk === undefined ? null : b.atRisk,
          ytd: isNum(h.ytdReturn) ? h.ytdReturn : null, alloc: isNum(h.allocationPct) ? h.allocationPct : null,
          monthly: h.monthly || [],
        });
      }
    }
  }
  return out;
}

// ── regions with instruments ─────────────────────────────────────────────────────

export function regionModel(geoList, held) {
  const heldById = new Map(held.map(h => [h.id, h]));
  const byRegion = new Map(REGION_ORDER.map(r => [r, []]));
  const placed = new Set();
  const tile = (id, name, close, h) => ({
    id, name, close: isNum(close) ? close : null, held: !!h,
    target: h ? h.targetRate : null, achieved: h ? h.ytd : null, atRisk: h ? h.atRisk : null,
  });
  for (const g of geoList || []) {
    const id = _id(g.id);
    placed.add(id);
    byRegion.get(byRegion.has(g.region) ? g.region : 'Other').push(tile(id, g.name || id, g.close, heldById.get(id)));
  }
  for (const h of held) if (!placed.has(h.id)) byRegion.get('Other').push(tile(h.id, h.id, null, h));
  return REGION_ORDER
    .map(region => ({
      region,
      tiles: byRegion.get(region).sort((a, b) => (Number(b.held) - Number(a.held)) || a.name.localeCompare(b.name)),
    }))
    .filter(r => r.tiles.length);
}

// ── monthly plot: expected vs actual per instrument ──────────────────────────────

// items: heldInstruments() rows to plot.  Months are the union of their month ends (ISO dates sort as text).
// Returns { months, lines: [{ id, expected: [%|null], actual: [%|null] }] } — cumulative, percent points.
export function monthlyPlot(items) {
  const months = [...new Set(items.flatMap(h => h.monthly.map(m => m.month)))].sort();
  const lines = items.map(h => {
    const byMonth = new Map(h.monthly.map(m => [m.month, m]));
    const pick = f => months.map(mo => { const m = byMonth.get(mo); return m && isNum(m[f]) ? m[f] * 100 : null; });
    return { id: h.id, expected: pick('target'), actual: pick('actual') };
  });
  return { months, lines };
}

// ── Agent commentary (deterministic, from the same numbers) ──────────────────────

// regions: buildRegionPlans(); fx(value, ccy) -> EUR | null.
export function commentaryText({ regions, held, fx }) {
  const lines = [];
  const names = regions.map(r => locationName(r.loc)).join(', ');
  const atRet = regions.map(r => fx(r.base.waterfall && r.base.waterfall.portfolioValue, r.ccy));
  const known = atRet.filter(isNum);
  lines.push(t('wn.comm.overall', {
    n: regions.length, regions: names, holdings: held.length,
    value: known.length ? fmtMoney(known.reduce((s, v) => s + v, 0), 'EUR') : '—',
  }));
  if (!held.length) {
    lines.push(t('wn.comm.no_holdings'));
    return lines.join('\n');
  }
  for (const r of regions) {
    const name = locationName(r.loc);
    const measured = r.breakdowns.filter(b => b.atRisk === true || b.atRisk === false);
    if (!measured.length) { lines.push(t('wn.comm.region_nodata', { region: name })); continue; }
    const risk = measured.filter(b => b.atRisk === true);
    lines.push(risk.length
      ? t('wn.comm.region_risk', { region: name, n: risk.length, m: measured.length, names: risk.map(b => t(`wn.label.${b.key}`)).join(', ') })
      : t('wn.comm.region_ok', { region: name, m: measured.length }));
  }
  const noFx = [...new Set(regions.filter(r => fx(1, r.ccy) === null).map(r => r.ccy))];
  if (noFx.length) lines.push(t('wn.comm.no_fx', { ccys: noFx.join(', ') }));
  return lines.join('\n');
}
