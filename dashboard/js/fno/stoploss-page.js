// ── FnO — ASML Stop-Loss page (Feature 60) ──────────────────────────────────
// Six numbered sections, each showing one step's real output.
// Reads GET /api/experience/fno/stoploss; Update posts the workflow route.
import { api } from './api.js';

const INSTRUMENT = 'ASML';
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const num = (v, d = 1) => (v === null || v === undefined) ? '—' : Number(v).toFixed(d);
const pct = v => (v === null || v === undefined) ? '—' : `${Number(v).toFixed(2)}%`;
const set = (id, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html; };
const note = text => `<div class="kpi-sub" style="margin-bottom:8px">${text}</div>`;

function table(heads, rows, empty) {
  if (!rows.length) return note(esc(empty));
  const th = heads.map(h => `<th style="padding:6px 8px;text-align:left;white-space:nowrap">${esc(h)}</th>`).join('');
  const tr = rows.map(r => `<tr>${r.map(c => `<td style="padding:5px 8px;border-top:1px solid var(--border)">${c}</td>`).join('')}</tr>`).join('');
  return `<div class="tbl-wrap"><table><thead><tr>${th}</tr></thead><tbody>${tr}</tbody></table></div>`;
}

function renderPrices(s) {
  if (!s) return set('sl-prices', note('No data yet. Build the stop-loss model first.'));
  const r = s.prices.refresh || {};
  let msg = 'Price refresh is off.';
  if (r.ok === false) msg = `Price refresh failed, stored prices used: ${esc(r.error)}`;
  else if (!r.skipped) {
    const fixed = (r.corrected || []).map(c => c.date);
    msg = `Last refresh: ${(r.added || []).length} bar(s) added ${esc((r.added || []).join(', '))}; `
      + `${fixed.length} corrected ${esc(fixed.slice(-10).join(', '))}${fixed.length > 10 ? ' (latest 10 shown)' : ''}.`;
  }
  set('sl-prices', note(`As of <b>${esc(s.as_of)}</b>, close <b>${num(s.close)}</b>. ${msg}`)
    + table(['Date', 'Open', 'High', 'Low', 'Close', 'Volume', 'vs 20-day average'],
      [...s.prices.bars].reverse().map(b => [esc(b.date), num(b.open), num(b.high), num(b.low), num(b.close),
        num(b.volume, 0), `${num(b.volume_ratio, 2)}x`]), 'No bars.'));
}

const head = t => `<div style="margin:12px 0 4px"><b>${t}</b></div>`;

const ownTable = arms => table(['Stop', 'Entries', 'Not taken', 'Hit rate', 'Average result', 'Average loss', 'Worst', 'Stop distance'],
  Object.values(arms).map(a => [esc(a.label), a.entries, `${num(a.not_taken_pct)}%`, `${num(a.hit_rate_pct)}%`,
    `${num(a.avg_result_pct, 3)}%`, pct(a.avg_loss_pct), pct(a.worst_pct), pct(a.avg_stop_distance_pct)]), '—');

const tradeTable = arms => table(['Stop', 'Return', 'Sharpe', 'Max drawdown', 'Trades', 'Win rate', 'Average loss',
  'Stopped out', 'Long: trades / sum', 'Short: trades / sum'],
Object.values(arms).map(a => [esc(a.label), pct(a.return_pct), num(a.sharpe, 2), pct(a.max_drawdown_pct), a.trades,
  `${num(a.win_rate_pct)}%`, pct(a.avg_loss_pct), a.stopped, `${a.long_trades} / ${pct(a.long_sum_pnl_pct)}`,
  `${a.short_trades} / ${pct(a.short_sum_pnl_pct)}`]), '—');

function todayStop(s) {
  const st = s && s.stop;
  if (!st) return note('No stop-loss model yet.');
  let html = head('Today') + note(`Stops for the next session, from data up to ${esc(s.as_of)}. In use: <b>${esc(st.active_label)}</b>.`);
  for (const [side, title, level] of [['long', 'If long (stop below)', 'support'], ['short', 'If short (stop above)', 'resistance']]) {
    const x = st[side];
    html += head(`${title}: ${num(x.used_stop)}`)
      + note(`Model picks ${num(x.model_stop)} (score ${num(x.model_score, 2)} = chance it is not touched in 5 days).`);
    if (x.reference) {
      html += note(`For comparison only: ${esc(x.reference.date)} ${esc(x.reference.field)} was ${num(x.reference.price)}; `
        + `model level minus that = ${num(x.reference.model_minus_reference)}.`);
    }
    html += table([`Candidate ${level}`, 'Candle date', 'From', 'Volume vs average', 'Candle', 'Model score', ''],
      x.candidates.map(k => [num(k.price), esc(k.date), esc(k.from), `${num(k.volume_ratio, 2)}x`, esc(k.candle),
        num(k.score, 2), k.chosen ? '<b>model pick</b>' : '']), 'No candidates.');
  }
  return html;
}

function openTrade(s) {
  const t = s && s.trade;
  let html = head('Open paper trade (no real orders)');
  if (!t) return html + note('None: needs the stop-loss model and the signal model.');
  const o = t.open;
  html += o
    ? note(`<b>Open ${esc(o.side)}</b> since ${esc(o.entry_date)} at ${num(o.entry)}. Stop for next session `
      + `<b>${num(o.next_stop)}</b>, target ${num(o.target)}, open result ${pct(o.unrealised_pct)}.`)
      + table(['Date', 'Stop', 'Target', 'Close'], t.daily_stops.map(d => [esc(d.date), num(d.stop), num(d.target), num(d.close)]), 'No daily stops yet.')
    : note('No open trade.');
  if (t.pending) {
    html += note(`<b>Waiting:</b> ${esc(t.pending.side)} enters at the next open (signal ${esc(t.pending.signal_date)}), `
      + `stop ${num(t.pending.stop)}, target ${num(t.pending.target)}.`);
  }
  if (t.closed) {
    html += head('Closed paper trades') + table(['Side', 'Entry date', 'Entry', 'Exit date', 'Exit', 'Why', 'Result'],
      t.closed.map(x => [esc(x.side), esc(x.entry_date), num(x.entry), esc(x.exit_date), num(x.exit), esc(x.reason),
        pct(x.pnl_pct)]), 'None yet.');
  }
  return html;
}

function renderStop(v) {
  const t = v.own_test;
  let html = note('Built on its own from prices and volume. No signal model is used. To rebuild: '
    + '<a href="/dashboard/ds.html">Data Science app</a>, Build page.')
    + note(`Status: <b>${esc(v.status.state)}</b>${v.status.stage ? ` (${esc(v.status.stage)})` : ''}. ${esc(v.status.message || '')}`);
  if (t) {
    html += `<div style="margin-bottom:6px"><b>${esc(t.verdict.text)}</b></div>`
      + note(`Round ${t.round}. Trained to ${esc(t.trained_to)}, tested ${esc(t.test_from)} to ${esc(t.test_to)}. Every day is tried as a long `
        + `and a short entry, held ${t.hold_horizon} days. Cost ${esc(t.cost_bps)} bps per side. Threshold ${t.p_min}, chosen on ${esc(t.p_min_period)}.`)
      + ownTable(t.arms)
      + head('What the model relies on') + note('Higher = the model gets worse more when this input is scrambled.')
      + table(['Input', 'Importance'], t.importance.map(i => [esc(i.name.replace(/_/g, ' ')), num(i.value, 4)]), '—');
  }
  set('sl-stop', html + todayStop(v.snapshot));
}

function renderSignal(v) {
  const a = v.applied;
  if (!a) {
    return set('sl-signal', note('Not applied yet. On the Data Science app: build ASML with Parameters = ASTA Signals, '
      + 'then "Apply to ASTA signals".'));
  }
  const m = a.signal_model;
  set('sl-signal', note(`Model <b>${esc(m.model)}</b>. Learned on all data to ${esc(m.train_end)}, `
    + `tested ${esc(m.test_start)} to ${esc(m.test_end)}.`)
    + note(`Its own test result: return ${pct(m.test_return_pct)}, Sharpe ${num(m.test_sharpe, 2)}, drawdown ${pct(m.test_mdd_pct)}, `
      + `${esc(m.test_trades)} position changes. ${esc(a.signals_total)} signals in the test years.`)
    + head('Latest test signals')
    + table(['Signal date', 'Signal', 'Close', 'Target'],
      a.recent_signals.map(x => [esc(x.date), `<b>${esc(x.signal)}</b>`, num(x.close), num(x.target)]), 'No signals.'));
}

function renderTrades(v) {
  const a = v.applied;
  const html = a
    ? note(`Same ASTA signals, ${esc(a.test_from)} to ${esc(a.test_to)}. Cost ${esc(a.cost_bps)} bps per side. Sharpe uses a `
      + `${esc(a.risk_free_pct)}% risk-free rate. Buy and hold: ${num(a.buy_and_hold_pct)}%.`) + tradeTable(a.arms)
    : note('Not applied yet.');
  set('sl-trades', html + openTrade(v.snapshot));
}

function renderCheck(v) {
  const a = v.applied;
  let html = `<div style="margin-bottom:6px">Stop alone: <b>${v.own_test ? esc(v.own_test.verdict.text) : 'not built'}</b></div>`
    + `<div style="margin-bottom:6px">On the signals: <b>${a ? esc(a.verdict.text) : 'not applied'}</b></div>`;
  const pair = (o, k, suffix = '') => o ? `${num(o.model[k], 2)}${suffix} / ${num(o.simple[k], 2)}${suffix}` : '—';
  html += head('Fine-tune log (model / simple rule, test years)')
    + table(['Round', 'When', 'Note', 'Settings changed', 'Stop alone: avg result', 'Hit rate', 'Avg loss',
      'On signals: return', 'Sharpe', 'Max drawdown'],
    [...v.rounds].reverse().map(r => [r.round, esc(r.at.slice(0, 10)), esc(r.note || '—'), esc(r.changed),
      pair(r.own_test, 'avg_result_pct', '%'), pair(r.own_test, 'hit_rate_pct', '%'), pair(r.own_test, 'avg_loss_pct', '%'),
      pair(r.applied, 'return_pct', '%'), pair(r.applied, 'sharpe'), pair(r.applied, 'max_drawdown_pct', '%')]), 'No rounds yet.');
  set('sl-check', html);
}

function renderValidation(v) {
  const x = v.validation;
  if (!x) {
    return set('sl-validation', note('<b>Locked.</b> 2025 onwards has not been computed. Run it from the Data Science app '
      + 'once the test results are better.'));
  }
  set('sl-validation', note(`Run ${esc(x.run_at.slice(0, 10))} on round ${x.round}, ${esc(x.from)} to ${esc(x.to)}. Run ${x.runs.length} time(s).`)
    + head(esc(x.own_verdict.text)) + ownTable(x.own_arms) + head(esc(x.verdict.text)) + tradeTable(x.arms));
}

function render(v) {
  renderPrices(v.snapshot);
  renderStop(v);
  renderSignal(v);
  renderTrades(v);
  renderCheck(v);
  renderValidation(v);
}

export async function loadStoplossPage() {
  set('sl-msg', '');
  try {
    render(await api(`/api/experience/fno/stoploss?instrument=${INSTRUMENT}`));
  } catch (e) {
    set('sl-msg', esc(e.message));
  }
}

export async function updateStoploss() {
  const btn = document.getElementById('sl-update');
  if (btn) btn.disabled = true;
  set('sl-msg', 'Updating prices, stops and trades…');
  try {
    render(await api(`/api/v1/workflow/stoploss/${INSTRUMENT}/update`, 'POST'));
    set('sl-msg', '');
  } catch (e) {
    set('sl-msg', esc(e.message));
  } finally {
    if (btn) btn.disabled = false;
  }
}
