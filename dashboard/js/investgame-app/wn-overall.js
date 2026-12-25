// ── What I Need — overall profile: Europe + India + US in EUR ────────────────
// Each location keeps its own plan in its own currency. A location counts when it has a saved plan;
// the one open in the form counts with the figures on screen. Results come from the same calculate
// endpoint as the page; rates from GET /api/v1/experience/rita/fx (cached daily rates).
import { mkChart, C } from '../shared/charts.js';
import { api, apiFetch } from './api.js';

const LOCS = { europe: { name: 'Europe', ccy: 'EUR' }, india: { name: 'India', ccy: 'INR' }, us: { name: 'US', ccy: 'USD' } };
const CALC_PATH = '/api/experience/invest-game/retirement-plan/calculate';
const PLAN_PATH = '/api/experience/invest-game/retirement-plan';

const _saved = {};        // loc → saved inputs
const _results = {};      // inputs JSON → calculate result
let _rates = null;        // units per 1 EUR: { INR, USD }
let _seq = 0;

const fmt  = v => (v < 0 ? '−' : '') + '€' + Math.abs(Math.round(v)).toLocaleString('en-US');
const fmtK = v => v < 0 ? '−' + fmtK(-v)
  : '€' + (v >= 1e6 ? (v / 1e6).toFixed(2).replace(/\.?0+$/, '') + 'M' : Math.round(v / 1000) + 'k');

export function setSavedPlan(loc, inputs) { _saved[loc] = inputs; }

// Saved plans of the signed-in user (signed out there are none)
export async function loadSavedPlans() {
  const token = sessionStorage.getItem('auth_token');
  if (!token) return;
  await Promise.all(Object.keys(LOCS).map(async loc => {
    const plan = await apiFetch(PLAN_PATH + '?location=' + loc, { headers: { 'Authorization': `Bearer ${token}` } });
    if (plan && plan.saved && plan.inputs) _saved[loc] = plan.inputs;
  }));
}

async function loadRates() {
  if (_rates && _rates.INR && _rates.USD) return _rates;
  const [inr, usd] = await Promise.all(['INR', 'USD'].map(q => apiFetch(`/api/v1/experience/rita/fx?base=EUR&quote=${q}`)));
  _rates = { INR: inr && inr.rate, USD: usd && usd.rate };
  return _rates;
}

async function calcCached(inputs) {
  const key = JSON.stringify(inputs);
  if (!_results[key]) _results[key] = await api(CALC_PATH, 'POST', inputs);
  return _results[key];
}

const point = (x, sim, age) => (x.long || x.r)[sim].points.find(q => q.age === age);
const at = (x, sim, age, field) => point(x, sim, age)?.[field] ?? 0;
const total = (parts, f) => parts.reduce((s, x) => s + f(x) / x.rate, 0);
// points are taken at the start of a year: the year's closing savings is the next point
// without that point's own events (a house sale must not hide the year before it)
const closing = (x, sim, age) => {
  const next = point(x, sim, age + 1);
  if (!next) return at(x, sim, age, 'savings');
  return next.savings - (next.events || []).reduce((sum, e) => sum + (e.kind === 'expense' ? -e.amount : e.amount), 0);
};
const agesTo120 = parts => {
  const from = Math.min(...parts.map(x => x.p.now));
  return Array.from({ length: 120 - from + 1 }, (_, i) => from + i);
};
// the age the savings run out (null = not by 120); one location keeps the calculation's own figure
function savingsOutAge(parts, sim) {
  if (parts.length === 1) return parts[0].r[sim].savingsOut ?? null;
  return agesTo120(parts).find(a => total(parts, x => at(x, sim, a, 'savings')) < -0.5
    || total(parts, x => closing(x, sim, a)) < -0.5) ?? null;
}

// parts: [{ p: inputs, r: result, rate: units per EUR }] → sums in EUR by age
export function combine(parts) {
  const sum = (list, f) => list.reduce((s, x) => s + f(x), 0);
  const byAge = parts[0].r.byAge.map((first, i) => {
    const on = parts.map(x => ({ c: x.r.byAge[i], rate: x.rate })).filter(x => !x.c.off);
    if (!on.length) return { age: first.age, off: true };
    const cell = { age: first.age, off: false };
    ['monthly', 'need', 'income', 'fromSavings', 'savings', 'portfolio']
      .forEach(f => { cell[f] = sum(on, x => x.c[f] / x.rate); });
    cell.share = cell.need > 0 ? cell.monthly / cell.need : 0;
    return cell;
  });
  // the plot stops at the shortest plan, so a plan ending does not look like money lost
  const from = Math.min(...parts.map(x => x.p.now));
  const until = Math.min(...parts.map(x => x.p.end));
  const ages = [];
  for (let a = from; a <= until; a++) ages.push(a);
  const series = (sim, field) => ages.map(age => sum(parts, x => {
    const pt = x.r[sim].points.find(q => q.age === age);
    return pt ? pt[field] / x.rate : 0;
  }));
  // a savings line stops at zero the year the total runs out — no minus values
  const line = sim => {
    const out = savingsOutAge(parts, sim);
    return series(sim, 'savings').map((v, i) => (out === null || ages[i] < out ? v : ages[i] === out ? 0 : null));
  };
  return {
    byAge, ages,
    portfolio: series('withInvesting', 'portfolio'),
    withInv: line('withInvesting'),
    without: line('withoutInvesting'),
  };
}

// The line under the card. One location: the same figures as the line lower on the page.
// Several: their money is pooled by age; parts[].long is each plan calculated to age 120.
export function summary(parts) {
  const sum = f => total(parts, f);
  const exit = Math.max(...parts.map(x => x.p.exit));
  const savingsOut = savingsOutAge(parts, 'withoutInvesting') ?? `beyond ${parts.length === 1 ? parts[0].p.end : 120}`;
  // invested money is only sold from the exit age, so an earlier dip is not running out
  const moneyOut = parts.length === 1 ? parts[0].r.withInvesting.portfolioOut
    : agesTo120(parts).find(a => a >= exit
      && sum(x => closing(x, 'withInvesting', a) + at(x, 'withInvesting', a + 1, 'portfolio')) < -0.5) ?? null;
  // the big event = the earliest one time expense in any plan
  const events = parts.flatMap(x => x.r.withInvesting.points
    .filter(q => (q.events || []).some(e => e.kind === 'expense')).map(q => q.age));
  let big = '';
  if (events.length) {
    const age = Math.min(...events);
    const have = sum(x => at(x, 'withInvesting', age, 'savings'));
    big = have >= 0
      ? ` · For the big event at age ${age}, you are well-funded and you will have ${fmt(have)} remaining`
      : ` · For the big event at age ${age}, you are short by ${fmt(-have)}: save ${fmt(-have)} more by age ${age}`;
  }
  return {
    text: `With savings, lasts till ${savingsOut} · With investment, lasts till ${moneyOut ?? 'beyond 120'}${big}`,
    ok: sum(x => x.r.atRet.monthly) >= sum(x => x.r.atRet.need),
  };
}

function draw(o, retAges) {
  const cls = c => [c.off ? 'off' : '', retAges.includes(c.age) ? 'ret' : ''].filter(Boolean).join(' ');
  const row = (label, f, format, rowCls = '') => `<tr class="${rowCls}"><td>${label}</td>` + o.byAge.map(c => {
    const ok = rowCls === 'total' && !c.off && c.share >= 1 ? ' ok' : '';
    return `<td class="${cls(c)}${ok}">${c.off ? '—' : format(c[f])}</td>`;
  }).join('') + '</tr>';
  document.getElementById('wn-all-head').innerHTML = '<tr><th>Age</th>' + o.byAge.map(c => `<th class="${cls(c)}">${c.age}</th>`).join('') + '</tr>';
  document.getElementById('wn-all-body').innerHTML = [
    row('Available', 'monthly', fmt, 'total'), row('Need', 'need', fmt, 'need'),
    row('Investing', 'income', fmt), row('From savings', 'fromSavings', fmt),
    row('Savings', 'savings', fmtK), row('Portfolio', 'portfolio', fmtK),
  ].join('');

  const mono = { family: C.mono, size: 10 };
  const round = v => (v === null ? null : Math.round(v));
  const annotations = {};
  retAges.filter(a => o.ages.includes(a)).forEach(a => {
    annotations['ret' + a] = {
      type: 'line', xMin: o.ages.indexOf(a), xMax: o.ages.indexOf(a), borderColor: C.t4, borderWidth: 1, borderDash: [3, 3],
      label: { display: true, content: `Retire ${a}`, position: 'start', backgroundColor: C.t4, padding: 3, font: { family: C.mono, size: 9 } },
    };
  });
  mkChart('wn-all-port', {
    type: 'line',
    data: {
      labels: o.ages,
      datasets: [
        { label: 'Portfolio', data: o.portfolio.map(round), borderColor: 'rgba(0,86,184,.5)', backgroundColor: 'rgba(0,86,184,.06)', fill: 'origin', borderWidth: 1, pointRadius: 0 },
        { label: 'Savings, with investment', data: o.withInv.map(round), borderColor: C.build, borderWidth: 2, pointRadius: 0 },
        { label: 'Savings, without', data: o.without.map(round), borderColor: C.t3, borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { position: 'top', align: 'end', labels: { usePointStyle: true, pointStyle: 'line', boxWidth: 18, padding: 8, font: { size: 10 } } },
        tooltip: { callbacks: {
          title: i => 'Age ' + i[0].label,
          label: c => (c.parsed.y === null ? null : c.dataset.label + ': ' + fmt(c.parsed.y)),
        } },
        annotation: { annotations },
      },
      scales: {
        x: { grid: { display: false }, ticks: { font: mono, maxTicksLimit: 11, maxRotation: 0 } },
        y: { grid: { color: 'rgba(0,0,0,.035)' }, min: 0, ticks: { callback: fmtK, font: mono, maxTicksLimit: 5 } },
      },
    },
  });
}

// current: { loc, inputs, result, edited } — the plan on screen
export async function renderOverall(current) {
  const seq = ++_seq;
  const rates = await loadRates();
  const others = Object.keys(_saved).filter(l => l !== current.loc);
  // an untouched preset is not the user's money once other locations have saved plans
  const useCurrent = current.edited || !!_saved[current.loc] || !others.length;
  const parts = [], used = [], noRate = [], failed = [];
  for (const loc of Object.keys(LOCS)) {
    const onScreen = loc === current.loc && useCurrent;
    if (!onScreen && (loc === current.loc || !_saved[loc])) continue;
    const { name, ccy } = LOCS[loc];
    const rate = ccy === 'EUR' ? 1 : rates[ccy];
    if (!rate) { noRate.push(name); continue; }
    try {
      const p = onScreen ? current.inputs : _saved[loc];
      const r = onScreen ? current.result : await calcCached(p);
      parts.push({ p, r, rate });
      used.push(name);
    } catch (e) {
      failed.push(name);
    }
  }
  // pooled run-out ages can fall after a plan's own end, so follow each plan to 120
  if (parts.length > 1) {
    try {
      await Promise.all(parts.map(async x => { x.long = await calcCached({ ...x.p, end: 120 }); }));
    } catch (e) {
      parts.forEach(x => { x.long = null; });
    }
  } else if (parts.length) parts[0].long = parts[0].r;
  if (seq !== _seq) return;     // a newer render is under way

  const left = Object.values(LOCS).map(l => l.name).filter(n => !used.includes(n) && !noRate.includes(n) && !failed.includes(n));
  const note = [];
  if (left.length) note.push(`Not included (no saved plan): ${left.join(', ')}`);
  if (noRate.length) note.push(`Not included (no exchange rate): ${noRate.join(', ')}`);
  if (failed.length) note.push(`Could not calculate: ${failed.join(', ')}`);
  if (used.includes('India')) note.push(`€1 = ₹${rates.INR.toFixed(2)}`);
  if (used.includes('US')) note.push(`€1 = $${rates.USD.toFixed(4)}`);
  document.getElementById('wn-all-badge').textContent = used.length ? `${used.join(' + ')} · EUR` : 'EUR';
  document.getElementById('wn-all-note').textContent = note.join(' · ');
  document.getElementById('wn-all-grid').hidden = !parts.length;
  const fb = document.getElementById('wn-all-fb');
  const line = parts.length && parts.every(x => x.long) ? summary(parts) : null;
  fb.hidden = !line;
  if (line) {
    fb.textContent = line.text;
    fb.className = 'wn-fb' + (line.ok ? ' ok' : '');
  }
  if (parts.length) draw(combine(parts), [...new Set(parts.map(x => x.p.ret))]);
}
