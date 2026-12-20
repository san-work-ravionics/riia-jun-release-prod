// ── Invest Game App — Stock View ──────────────────────────────────────────────
// Search any listed stock; the backend fetches the last 12 months of daily prices (yfinance, cached 1h) and
// returns the technical view. This module only renders it (information only — no plots yet).
//   GET /api/experience/invest-game/stock-view/search?q=
//   GET /api/experience/invest-game/stock-view?ticker=
import { api } from './api.js';
import { mkChart, C } from '../shared/charts.js';

const BASE = '/api/experience/invest-game/stock-view';
let _wired = false, _loadSeq = 0, _searchSeq = 0, _timer = null;

const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const n = (v, d = 2) => v == null ? '—' : Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
const pc = (v, d = 1) => v == null ? '—' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(d) + '%';
const cls = v => v == null ? '' : v > 0 ? 'up' : v < 0 ? 'dn' : '';
const big = v => v == null ? '—' : v >= 1e9 ? (v / 1e9).toFixed(2) + 'B' : v >= 1e6 ? (v / 1e6).toFixed(2) + 'M' : v >= 1e3 ? (v / 1e3).toFixed(1) + 'k' : String(Math.round(v));
const tile = (l, v, s = '', c = '') => `<div class="sv-tile"><div class="l">${esc(l)}</div><div class="v ${c}">${v}</div>${s ? `<div class="s">${s}</div>` : ''}</div>`;
const line = (k, t) => `<div class="sv-line"><span class="k">${esc(k)}</span>${t}</div>`;
const badge = (el, text, kind) => { el.textContent = text; el.className = 'badge ' + kind; };
const kindOf = w => /up|bull|above|rising|oversold|confirmed by/.test(w) ? 'ok' : /down|bear|below|falling|overbought/.test(w) ? 'warn' : 'neu';
const status = (t, k = 'neu') => badge($('sv-status'), t, k);

// Returns true when the view was drawn; false when it failed (the caller may fall back to a search).
async function load(ticker, label, { quiet = false } = {}) {
  const my = ++_loadSeq;
  $('sv-results').hidden = true;
  status('Loading ' + ticker + '…', 'run');
  try {
    const v = await api(`${BASE}?ticker=${encodeURIComponent(ticker)}`);
    if (my !== _loadSeq) return true;   // a newer request replaced this one
    render(v, label);
    status(v.ticker + (v.cached ? ' · cached' : ' · live'), 'ok');
    return true;
  } catch (e) {
    if (my !== _loadSeq) return true;
    $('sv-body').hidden = true;         // never leave the previous stock under an error for a new one
    status(quiet && e.status === 404 ? 'Searching…' : (e.message || 'Could not load'), 'neu');
    return false;
  }
}


// Plot: close line + the swing zig-zag, each swing marked and labelled (HH / HL / LH / LL).
function dowChart(id, blk) {
  const { dates, close } = blk.series;
  const at = {};
  dates.forEach((dt, i) => { at[dt] = i; });
  const sw = blk.swings.filter(x => x.date in at);
  const zig = dates.map(() => null);
  sw.forEach(x => { zig[at[x.date]] = x.price; });
  const swing = sw.map(x => ({ i: at[x.date], ...x }));
  const labelPlugin = {
    id: id + '-labels',
    afterDatasetsDraw(chart) {
      const { ctx } = chart, m = chart.getDatasetMeta(1);
      ctx.save(); ctx.font = '600 10px ' + C.mono; ctx.textAlign = 'center';
      swing.forEach(x => {
        if (!x.label) return;
        const pt = m.data[x.i]; if (!pt) return;
        const up = x.kind === 'high';
        ctx.fillStyle = (x.label === 'HH' || x.label === 'HL') ? C.build : (x.label === 'LH' || x.label === 'LL') ? C.danger : C.t3;
        ctx.fillText(x.label + (x.pending ? '?' : ''), pt.x, pt.y + (up ? -9 : 15));
      });
      ctx.restore();
    },
  };
  mkChart(id, {
    type: 'line',
    data: {
      labels: dates,
      datasets: [
        { label: 'Close', data: close, borderColor: C.run, borderWidth: 1.4, pointRadius: 0, tension: 0 },
        { label: 'Swing high / low', data: zig, borderColor: 'rgba(107,47,160,.55)', borderWidth: 1.2, borderDash: [4, 3],
          spanGaps: true, showLine: true, tension: 0,
          pointStyle: dates.map((_, i) => { const x = swing.find(w => w.i === i); return x ? 'triangle' : false; }),
          pointRotation: dates.map((_, i) => { const x = swing.find(w => w.i === i); return x && x.kind === 'high' ? 180 : 0; }),
          pointRadius: zig.map(v => v == null ? 0 : 5),
          pointBackgroundColor: dates.map((_, i) => { const x = swing.find(w => w.i === i); return x && x.pending ? '#fff' : C.mon; }),
          pointBorderColor: C.mon, pointBorderWidth: 1.6 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false, interaction: { mode: 'nearest', intersect: false },
      plugins: {
        legend: { position: 'top', labels: { usePointStyle: true, boxWidth: 18, font: { size: 11 } } },
        tooltip: { callbacks: { label: c => c.parsed.y == null ? '' : `${c.dataset.label}: ${n(c.parsed.y)}` } },
      },
      scales: {
        x: { grid: { color: 'rgba(0,0,0,.035)' }, ticks: { maxTicksLimit: 8, font: { family: C.mono, size: 10 } } },
        y: { grid: { color: 'rgba(0,0,0,.035)' }, ticks: { font: { family: C.mono, size: 10 } } },
      },
    },
    plugins: [labelPlugin],
  });
}

function volTile(v) {
  if (!v || !v.available) return tile('Volume', '—', 'no volume data');
  return tile('Volume', v.upDownRatio20 == null ? '—' : `${v.upDownRatio20.toFixed(2)}× up/down`,
    `OBV ${esc(v.obvState)}${v.lastVsAvg20 != null ? ` · latest ${v.lastVsAvg20.toFixed(2)}× avg` : ''}`);
}

function render(v, label) {
  const p = v.price, t = v.trend, d = v.dow, r = v.rsi, o = v.other, s = v.summary;
  $('sv-body').hidden = false;

  $('sv-head').innerHTML =
    `<div class="card-hdr"><span class="card-title">${esc(label || v.ticker)}</span><span class="badge ${v.source && v.source.kind === 'stored' ? 'ok' : 'neu'}">${esc(v.source ? v.source.label : v.ticker)} · ${esc(v.ticker)} · to ${esc(p.asOf)}</span></div>` +
    `<div class="sv-grid">` +
    tile('Last close', n(p.last), `${p.bars.toLocaleString()} daily bars since ${esc(p.from)}`) +
    tile('1 day', pc(p.change1d), '', cls(p.change1d)) +
    tile('1 month', pc(p.change1m), '', cls(p.change1m)) +
    tile('6 months', pc(p.change6m), '', cls(p.change6m)) +
    tile(p.bars > 300 ? 'Whole period' : '12 months', pc(p.changeAll), '', cls(p.changeAll)) +
    tile('52-week range', `${n(p.low52w)} – ${n(p.high52w)}`, `${pc(p.fromHigh52wPct)} from the high`) +
    `</div>`;

  badge($('sv-lean'), `${s.lean} · ${s.score > 0 ? '+' : ''}${s.score} of ${s.of}`, s.lean === 'bullish' ? 'ok' : s.lean === 'bearish' ? 'warn' : 'neu');
  const ptsHtml = `<ul class="sv-pts">` + s.points.map(x =>
    `<li><span class="n">${esc(x.name)}</span><span class="${x.score > 0 ? 'up' : x.score < 0 ? 'dn' : ''}">${x.score > 0 ? 'Bullish' : x.score < 0 ? 'Bearish' : 'Neutral'}</span><span>${esc(x.text)}</span></li>`).join('') + `</ul>`;

  badge($('sv-trend-badge'), `Long term: ${t.primary} · Medium term: ${t.secondary}`, kindOf(t.primary));
  const cross = t.lastCross ? `Last 50/200-week cross: ${esc(t.lastCross.kind)} cross on ${esc(t.lastCross.date)} (${t.lastCross.barsAgo} weeks ago).` : 'No 50/200 cross in this period.';
  $('sv-trend').innerHTML =
    `<div class="sv-grid">` +
    tile('50-week average', n(t.sma50), `price ${pc(t.vsSma50Pct)} · ${esc(t.slope50State)} (${pc(t.slope50Pct)} in 4 weeks)`) +
    tile('200-week average', n(t.sma200), `price ${pc(t.vsSma200Pct)} · ${esc(t.slope200State)} (${pc(t.slope200Pct)} in 4 weeks)`) +
    tile('50 vs 200', esc(t.crossState)) +
    tile('EMA 20', n(t.ema.ema20), `price ${pc(t.ema.vsEma20Pct)} · ${t.ema.ema20Rising ? 'rising' : 'falling'}`) +
    tile('ATR (14)', n(t.atr.value), t.atr.pctOfPrice == null ? '' : `${t.atr.pctOfPrice.toFixed(1)}% of price`) +
    volTile(t.volumeObs) + `</div>`;
  const trendLines = line('Long term', esc(t.primaryWhy)) + line('Medium term', esc(t.secondaryWhy)) + line('Cross', cross);

  badge($('sv-dow-badge'), `Monthly: ${d.monthly.verdict} · Weekly: ${d.primary.verdict} · Daily: ${d.recent.verdict}`, kindOf(d.primary.verdict));
  const vol = d.volume;
  dowChart('sv-dow-c0', d.monthly);
  dowChart('sv-dow-c1', d.primary);
  dowChart('sv-dow-c2', d.recent);
  $('sv-dow').innerHTML =
    line('Long term (monthly)', `<b>${esc(d.monthly.verdict)}</b> — ${esc(d.monthly.reason)}`) +
    line('Primary (weekly)', `<b>${esc(d.primary.verdict)}</b> — ${esc(d.primary.reason)}`) +
    line('Recent (daily)', `<b>${esc(d.recent.verdict)}</b> — ${esc(d.recent.reason)} The two views ${esc(d.primaryVsRecent)}.`) +
    line('Volume check', `Last 26 weeks: ${esc(vol.state)}${vol.ratio != null ? ` (up weeks average ${vol.ratio.toFixed(2)}× the volume of down weeks)` : ''} → ${esc(d.confirmation)}.`) +
    `<div class="sv-note">${esc(d.note)} Triangles mark swing highs (▼) and lows (▲); a hollow triangle with a ? is the newest swing, not yet confirmed (it can still move); HH/HL = higher high / higher low, LH/LL = lower high / lower low. Hover a point for its price.</div>`;

  badge($('sv-rsi-badge'), r.value == null ? 'n/a' : `${r.value.toFixed(1)} · ${r.zone}`, kindOf(r.zone));
  const since = (x, w) => x == null ? `never ${w} in this period` : x === 0 ? `${w} today` : `${w} ${x} weeks ago`;
  $('sv-rsi').innerHTML = r.value == null ? line('RSI', 'Not enough data.') :
    `<div class="sv-grid">` +
    tile('RSI now', r.value.toFixed(1), esc(r.zone)) +
    tile('5-week change', (r.change5d > 0 ? '+' : '') + (r.change5d ?? 0).toFixed(1), '', cls(r.change5d)) +
    tile('1-year range', `${n(r.low1y, 0)} – ${n(r.high1y, 0)}`) +
    tile('Last year', `${r.overboughtDays1y} days ≥ ${r.overbought}`, `${r.oversoldDays1y} days ≤ ${r.oversold}`) +
    tile('MACD (12, 26, 9)', n(o.macd.macd), `${esc(o.macd.state)} · histogram ${o.macd.histRising ? 'rising' : 'falling'}`) +
    tile('Bollinger %B (20, 2)', o.bollinger.percentB == null ? '—' : o.bollinger.percentB.toFixed(2), esc(o.bollinger.state)) + `</div>` +
    line('History', `${esc(since(r.daysSinceOverbought, 'overbought'))}; ${esc(since(r.daysSinceOversold, 'oversold'))}.`);

  const m = o.macd, b = o.bollinger, vo = o.volatility, dd = o.drawdown, vu = o.volume;
  const otherLines =
    line('MACD (12, 26, 9, weekly)', `${esc(m.state)}; MACD ${n(m.macd)} vs signal ${n(m.signal)}; ${m.aboveZero ? 'above' : 'below'} zero; histogram ${m.histRising ? 'rising' : 'falling'}.` +
      (m.lastCross ? ` Last ${esc(m.lastCross.kind)} cross ${m.lastCross.barsAgo} weeks ago.` : '')) +
    line('Bollinger (20, 2, weekly)', `${esc(b.state)}${b.percentB != null ? ` (%B ${b.percentB.toFixed(2)})` : ''}.`) +
    line('Volatility', `20-day ${vo.annual20dPct == null ? '—' : vo.annual20dPct.toFixed(1) + '%'} a year; 1-year ${vo.annual1yPct == null ? '—' : vo.annual1yPct.toFixed(1) + '%'} a year.`) +
    line('Drawdown', `${pc(dd.currentPct)} below the period high now; worst ${pc(dd.maxPct)}.`) +
    line('Volume', `20-day average ${big(vu.avg20d)} vs 1-year average ${big(vu.avg1y)}${vu.ratio != null ? ` (${vu.ratio.toFixed(2)}×)` : ''}.`);

  const col = (title, html) => `<div class="sv-col"><div class="sv-sub"><span>${title}</span></div>${html}</div>`;
  $('sv-summary').innerHTML = `<div class="sv-row sv-row3">` +
    col('Summary', ptsHtml) + col('Trend (weekly)', trendLines) + col('Other indicators', otherLines) + `</div>`;
}

async function search(q) {
  const my = ++_searchSeq;
  const box = $('sv-results');
  try {
    const r = await api(`${BASE}/search?q=${encodeURIComponent(q)}`);
    if (my !== _searchSeq) return;
    if (!r.results.length) { box.innerHTML = '<div class="sv-res"><span>Nothing found — try the ticker, e.g. NVDA, ^NSEI, GC=F or BTC-USD.</span></div>'; box.hidden = false; return; }
    box.innerHTML = r.results.map(x =>
      `<div class="sv-res" data-t="${esc(x.ticker)}" data-n="${esc(x.name)}"><b>${esc(x.ticker)}</b><span>${esc(x.name)} · ${esc(x.exchange)} · ${esc(x.quote_type)}${x.stored ? ' · <b>stored</b>' : ''}</span></div>`).join('');
    box.hidden = false;
    box.querySelectorAll('.sv-res[data-t]').forEach(el => el.addEventListener('click', () => {
      $('sv-q').value = el.dataset.t; load(el.dataset.t, el.dataset.n);
    }));
  } catch (e) {
    if (my !== _searchSeq) return;
    box.innerHTML = `<div class="sv-res"><span>${esc(e.message || 'Search failed')}</span></div>`; box.hidden = false;
  }
}

function wire() {
  if (_wired) return;
  _wired = true;
  const q = $('sv-q');
  const go = () => {
    const v = q.value.trim();
    if (!v) return;
    // Looks like a ticker (no spaces) → load it directly; otherwise search by name.
    if (/^[A-Za-z0-9.\-^=&]{1,20}$/.test(v)) load(v.toUpperCase(), null, { quiet: true }).then(ok => { if (!ok) search(v); });
    else search(v);
  };
  $('sv-go').addEventListener('click', go);
  q.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); clearTimeout(_timer); go(); } });
  q.addEventListener('input', () => {
    clearTimeout(_timer);
    const v = q.value.trim();
    if (v.length < 2) { $('sv-results').hidden = true; return; }
    _timer = setTimeout(() => search(v), 350);
  });
}

export function loadStockView() { wire(); }
