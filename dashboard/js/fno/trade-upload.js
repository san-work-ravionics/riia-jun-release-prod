// ── FnO Trade Analysis — upload your own trade sheet (F58) ─────────────────────
// Any layout (.xlsx / .csv): inspect -> the user corrects the guessed columns -> preview -> save.
// Stateless: the file is re-sent on every step.  Uploaded sheets are kept apart from the Zerodha
// Console data; the header selector picks which one the page shows.
// PERSONAL DATA: headers, samples, cell values and names are the user's own text -> always _esc.
//   POST   /api/v1/workflow/fno/trade-uploads/inspect | /preview | (save)
//   DELETE /api/v1/workflow/fno/trade-uploads/{id}?confirm=true
//   GET    /api/experience/fno/trade-analysis/uploads

import { apiBase } from './api.js';
import { ensureDevToken } from '../shared/dev-auth.js';
import { setEl } from '../shared/utils.js';
import { taSetSource, taGetSource } from './trade-analysis.js';   // cycle is safe: only used in functions

const _BASE = '/api/v1/workflow/fno/trade-uploads';
const _LIST = '/api/experience/fno/trade-analysis/uploads';
const _STATUS_PATH = '/api/v1/experience/fno/trade-analysis/import-status';

// [field, label, contract mode or buy/sell it belongs to, layout it belongs to (blank: both)]
const _FIELDS = [
  ['symbol', 'Contract', 'symbol'], ['underlying', 'Underlying', 'split'], ['expiry', 'Expiry'],
  ['strike', 'Strike', 'split'], ['option_type', 'CE/PE', 'split'], ['trade_date', 'Trade date', '', 'fills'],
  ['trade_time', 'Trade time (optional)', '', 'fills'], ['side', 'Buy/sell', 'side'], ['quantity', 'Quantity'],
  ['price', 'Price', '', 'fills'], ['entry_price', 'Entry price', '', 'round_trip'],
  ['exit_price', 'Exit price', '', 'round_trip'], ['pnl', 'P/L (optional)', '', 'round_trip'],
  ['strategy', 'Strategy (optional)', '', 'round_trip'], ['status', 'Status (optional)', '', 'round_trip'],
  ['expiry_type', 'Expiry type (optional)', '', 'round_trip'], ['segment', 'Segment (optional)', '', 'round_trip'],
  ['charges', 'Charges (optional)', '', 'fills'], ['lot_size', 'Lot size (optional)'],
];
const _STATUS = { closed: 'Closed', open: 'Open', exit_missing: 'Exit missing' };
const _plain = field => ((_FIELDS.find(f => f[0] === field) || [])[1] || field || '').replace(' (optional)', '');
// which limitation codes put a note on which panel (element ta-up-note-{panel})
const _NOTES = {
  recon: ['no_pnl_sheet'], overtrading: ['no_charges', 'no_fill_time', 'partial_fill_time'],
  buildup: ['no_lot_sizes'], rolls: ['no_charges', 'no_fill_time', 'partial_fill_time'],
  marketturn: ['no_spot_history'], spot: ['no_spot_history'], margintrap: ['no_cash'],
  suggestions: ['no_cash', 'no_spot_history'],
};

let _datasets = [];
let _hasImported = true;  // are there saved Zerodha Console trades besides the sheets?
let _limits = null;
let _file = null;
let _inspect = null;     // last inspect response
let _preview = null;     // last preview response, null once any choice changes
let _cols = {};          // field -> column index or null
let _sideValues = [];    // raw buy/sell values of the chosen column
let _sideMap = {};       // raw -> buy | sell | skip
let _lots = {};          // "UNDERLYING|YYYY-MM" -> what the user typed (never prefilled)
let _lotKeys = [];
let _dates = {};         // trade_date / expiry date analysis for the chosen columns
let _seq = 0;            // a changed file or choice discards answers still in flight
let _busy = false;
let _orderTouched = false;   // the user set "newest first" by hand: never re-guess over it

export const _esc = v => String(v == null ? '' : v)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const _el = id => document.getElementById(id);
const _val = id => (_el(id) || {}).value || '';
const _show = (id, on) => { const el = _el(id); if (el) el.style.display = on ? '' : 'none'; };
const _cell = c => `<td style="padding:4px 8px;white-space:nowrap">${c}</td>`;
const _tr = cells => `<tr>${cells.map(_cell).join('')}</tr>`;
const _opt = (value, label, selected) => `<option value="${_esc(value)}"${selected ? ' selected' : ''}>${_esc(label)}</option>`;
const _na = v => (v == null || v === '') ? 'Not available' : _esc(v);

function _msg(text) {
  const el = _el('ta-up-msg');
  if (!el) return;
  el.style.display = text ? '' : 'none';
  el.textContent = text || '';
}

// Readable text of an error body: {detail: {code, message}} | {detail: "..."} | {detail: [{msg}]}.
export function _errorText(status, body, fallback) {
  if (status === 429) return 'Too many requests. Wait a minute and try again.';
  const d = body && body.detail;
  if (d && typeof d === 'object' && !Array.isArray(d) && d.message) return String(d.message);
  if (Array.isArray(d)) return d.map(x => (x && x.msg) || String(x)).join('; ');
  return d ? String(d) : (fallback || 'Request failed');
}

// Own fetch: the shared api() hides the {code, message} of a 422.  Same 401 handling as api.js.
async function _req(path, method = 'GET', body = null, retried = false) {
  const token = sessionStorage.getItem('auth_token');
  const r = await fetch(apiBase() + path, {
    method, ...(body ? { body } : {}), headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (r.ok) return r.json();
  if (r.status === 401) {
    sessionStorage.removeItem('auth_token');
    if (!retried && await ensureDevToken(true)) return _req(path, method, body, true);
    if (!['localhost', '127.0.0.1', '0.0.0.0'].includes(location.hostname)) {
      sessionStorage.setItem('post_login_redirect', window.location.href);
      window.location.href = '/auth/google/login';
    }
    throw new Error('Session expired — please log in again');
  }
  const err = await r.json().catch(() => null);
  const e = new Error(_errorText(r.status, err, r.statusText));
  e.status = r.status;
  throw e;
}

// ── data source selector, banner and panel notes ──────────────────────────────

const _current = () => _datasets.find(d => d.id === taGetSource()) || null;

function _renderSource() {
  const ds = _current();
  const sel = _el('ta-src-select');
  if (sel) {
    sel.innerHTML = _opt('', 'Zerodha Console') + _datasets.map(d => _opt(d.id, `Uploaded: ${d.name}`)).join('');
    sel.value = ds ? ds.id : '';
  }
  // One saved set of trades: nothing to choose, so the selector only appears when there are two kinds.
  if (sel && sel.parentElement) sel.parentElement.style.display = _hasImported && _datasets.length ? 'flex' : 'none';
  const lims = (ds && ds.limitations) || [];
  const title = ds && _hasImported
    ? `<div style="font-weight:700">You are viewing an uploaded sheet: ${_esc(ds.name)}.</div>` : '';
  _show('ta-src-banner', !!(title || lims.length));
  setEl('ta-src-banner', ds
    ? title
      + `<ul style="margin:4px 0 0 18px;padding:0;font-size:12px">${lims.map(l => `<li>${_esc(l.message)}</li>`).join('')}</ul>`
    : '');
  Object.entries(_NOTES).forEach(([panel, codes]) => {
    const texts = lims.filter(l => codes.includes(l.code)).map(l => `<div>${_esc(l.message)}</div>`);
    _show(`ta-up-note-${panel}`, texts.length > 0);
    setEl(`ta-up-note-${panel}`, texts.join(''));
  });
}

export function taSrcChange(id) {
  const ds = _datasets.find(d => d.id === id) || null;
  const done = taSetSource(ds);
  _renderSource();
  return done;
}

function _renderList() {
  setEl('ta-up-list-body', _datasets.map(d => _tr([
    _esc(d.name), _esc(d.file_name), _esc(d.rows_saved), `${_esc(d.date_from)} → ${_esc(d.date_to)}`,
    `<button data-id="${_esc(d.id)}" onclick="taUpDelete(this.dataset.id)" style="padding:2px 10px;border:1px solid #dc2626;border-radius:6px;background:transparent;color:#dc2626;font-size:11px;cursor:pointer">Delete</button>`,
  ])).join(''));
}

// With no Console trades saved, the saved sheet IS the data: analyse it without being asked.
async function _useSavedData() {
  try {
    const st = await _req(_STATUS_PATH);
    _hasImported = !!(st && st.has_data);
  } catch (e) {
    _hasImported = true;   // unknown: leave the page as it is
  }
  if (_hasImported || taGetSource() || !_datasets.length) return;
  const latest = _datasets.reduce((a, b) => (String(b.created_at) > String(a.created_at) ? b : a));
  await taSetSource(latest, 'behaviour');
}

export async function loadUploads() {
  try {
    const out = await _req(_LIST);
    _datasets = (out && out.datasets) || [];
    _limits = (out && out.limits) || _limits;
  } catch (e) {
    _msg(e.message);
    return;
  }
  _renderList();
  _renderSource();
  if (taGetSource() && !_current()) await taSetSource(null);   // the shown sheet is gone
  await _useSavedData();
  _renderSource();
}

export async function taUpDelete(id) {
  if (!window.confirm('Delete this uploaded sheet and its trades? Your Console data is not affected.')) return;
  _msg('');
  try {
    await _req(`${_BASE}/${encodeURIComponent(id)}?confirm=true`, 'DELETE');
    if (taGetSource() === id) await taSrcChange('');
    await loadUploads();
  } catch (e) {
    _msg(e.message);
  }
}

// ── inspect ───────────────────────────────────────────────────────────────────

function _invalidate() {
  _seq += 1;
  _preview = null;
  _busy = false;
  _show('ta-up-preview', false);
  _syncButtons();
}

function _syncButtons() {
  const save = _el('ta-up-save-btn');
  const accept = !!(_el('ta-up-accept') || {}).checked;
  if (save) save.disabled = _busy || !_preview || !_preview.ok || (_preview.counts.rejected > 0 && !accept);
  // say why Save is blocked, right beside the button
  const why = _el('ta-up-save-why');
  if (why) {
    let text = '';
    if (_busy) text = 'Working…';
    else if (_preview && !_preview.ok) text = `Cannot save yet: ${(_preview.blockers || []).map(_blockerText).join('; ')}`;
    else if (_preview && _preview.counts.rejected > 0 && !accept) text = 'To save, tick the box above about unreadable rows.';
    why.textContent = text;
  }
  const prev = _el('ta-up-preview-btn');
  if (prev) prev.disabled = _busy || !_inspect;
}

function _reset() {
  _file = null;
  _inspect = null;
  _cols = {};
  _sideValues = [];
  _sideMap = {};
  _lots = {};
  _lotKeys = [];
  _dates = {};
  _invalidate();
  _show('ta-up-form', false);
  const input = _el('ta-up-file');
  if (input) input.value = '';
  const name = _el('ta-up-name');
  if (name) name.value = '';
}

export function taUpCancel() {
  _msg('');
  _reset();
}

async function _runInspect(sheet, headerRow) {
  _invalidate();
  _inspect = null;
  _show('ta-up-form', false);
  const seq = _seq;
  const fd = new FormData();
  fd.append('file', _file);
  if (sheet) fd.append('sheet', sheet);
  if (headerRow) fd.append('header_row', headerRow);
  _msg('');
  try {
    const out = await _req(`${_BASE}/inspect`, 'POST', fd);
    if (seq !== _seq) return;
    _applyInspect(out);
  } catch (e) {
    if (seq === _seq) _msg(e.message);
  }
}

function _applyInspect(out) {
  _inspect = out;
  _limits = out.limits || _limits;
  const g = out.guess || {};
  _cols = { ...(g.columns || {}) };
  _sideValues = out.side_values || [];
  _sideMap = { ...(g.side_values || {}) };
  _lots = {};
  _lotKeys = [];
  _dates = out.date_analysis || {};
  setEl('ta-up-sheet', (out.sheets || []).map(s => _opt(s, s, s === out.sheet)).join(''));
  const set = (id, v) => { const el = _el(id); if (el) el.value = v; };
  set('ta-up-sheet', out.sheet);
  set('ta-up-header-row', out.header_row);
  set('ta-up-layout', g.layout || 'fills');
  set('ta-up-contract-mode', g.contract_mode || 'symbol');
  set('ta-up-sidemode', g.side_mode || 'column');
  set('ta-up-unit', '');       // always confirmed by the user
  set('ta-up-datefmt', '');
  set('ta-up-expfmt', '');
  _orderTouched = false;
  const order = _el('ta-up-order');
  if (order) order.checked = out.row_order_guess === 'newest_first';
  const name = _el('ta-up-name');
  if (name && !name.value) name.value = String(out.file_name || '').replace(/\.[^.]+$/, '').slice(0, 80);
  _show('ta-up-form', true);
  _renderLayout();
  _renderMap();
  _renderDates();
  _renderSideValues();
  _renderLots();
  _syncButtons();
}

export function taUpFileChosen(files) {
  const file = files && files[0];
  _msg('');
  if (!file) return Promise.resolve();
  if (_limits && file.size > _limits.max_file_bytes) {
    _reset();
    _msg('The file is larger than the size limit');
    return Promise.resolve();
  }
  _file = file;
  const name = _el('ta-up-name');
  if (name) name.value = '';
  return _runInspect('', '');
}

// a different sheet or header row means different columns: inspect again
export function taUpSheetChanged(what) {
  if (!_file) return Promise.resolve();
  return _runInspect(_val('ta-up-sheet'), what === 'header' ? _val('ta-up-header-row') : '');
}

// ── mapping controls ──────────────────────────────────────────────────────────

const _mode = () => _val('ta-up-contract-mode') || 'symbol';
const _sideMode = () => _val('ta-up-sidemode') || 'column';
const _layout = () => _val('ta-up-layout') || 'fills';
const _used = ([, , only, layout]) => (!layout || layout === _layout())
  && (!only || (only === 'side' ? _sideMode() === 'column' : only === _mode()));

// a round-trip sheet has no row order or time of day to ask about
function _renderLayout() {
  _show('ta-up-order-row', _layout() === 'fills');
}

function _renderMap() {
  const columns = (_inspect && _inspect.columns) || [];
  setEl('ta-up-map', _FIELDS.filter(_used)
    .map(([field, label]) => `<label style="font-size:12px;color:var(--t3);display:flex;flex-direction:column;gap:2px">${_esc(label)}`
      + `<select id="ta-up-col-${field}" onchange="taUpMapChanged('${field}', this.value)" style="padding:4px 6px;border:1px solid var(--border);border-radius:6px;font-size:12px;background:var(--surface);color:var(--text)">`
      + _opt('', '—', _cols[field] == null)
      + columns.map(c => {
        const samples = (c.samples || []).slice(0, 2).join(', ');
        return _opt(c.index, `${c.header}${samples ? ` (${samples})` : ''}`, _cols[field] === c.index);
      }).join('')
      + '</select></label>').join(''));
}

const _dateExample = a => ((a && a.examples && a.examples[0]) || {}).raw || '';

function _renderDates() {
  [['trade_date', 'ta-up-datefmt', _layout() === 'fills'], ['expiry', 'ta-up-expfmt', _mode() === 'split' || _cols.expiry != null]].forEach(([key, id, used]) => {
    const a = _dates[key];
    const ask = used && !!a && a.status !== 'resolved';
    _show(`${id}-row`, ask);
    setEl(`${id}-q`, ask ? `Which way round are these dates? ${_esc(_dateExample(a))}` : '');
    if (!ask) { const el = _el(id); if (el) el.value = ''; }
  });
}

function _renderSideValues() {
  const on = _sideMode() === 'column';
  setEl('ta-up-sidevals', on ? _sideValues.map((raw, i) => `<label style="font-size:12px;color:var(--t3)">${_esc(raw)} `
    + `<select data-i="${i}" onchange="taUpMapChanged('side_values', this.value, this.dataset.i)" style="padding:4px 6px;border:1px solid var(--border);border-radius:6px;font-size:12px;background:var(--surface);color:var(--text)">`
    + _opt('', '—', !_sideMap[raw]) + _opt('buy', 'Buy', _sideMap[raw] === 'buy') + _opt('sell', 'Sell', _sideMap[raw] === 'sell')
    + _opt('skip', 'Skip these rows', _sideMap[raw] === 'skip') + '</select></label>').join('') : '');
}

function _renderLots() {
  setEl('ta-up-lots', _lotKeys.length && _val('ta-up-unit') === 'lots'
    ? '<div class="kpi-sub" style="margin-bottom:4px">Enter the lot size for each underlying and expiry. We do not fill it in for you.</div>'
      + '<div style="display:flex;gap:14px;flex-wrap:wrap">' + _lotKeys.map((key, i) => `<label style="font-size:12px;color:var(--t3)">${_esc(key.replace('|', ' '))} `
        + `<input type="number" min="1" step="1" data-i="${i}" value="${_esc(_lots[key] || '')}" onchange="taUpMapChanged('lot_sizes', this.value, this.dataset.i)" style="width:90px;padding:4px 6px;border:1px solid var(--border);border-radius:6px;font-size:12px;background:var(--surface);color:var(--text)"></label>`).join('')
      + '</div>'
    : '');
}

// what: the choice that changed.  Any change except the accept tick voids the preview.
export function taUpMapChanged(what, value, i) {
  if (what === 'accept') { _syncButtons(); return; }
  _msg('');
  _invalidate();
  if (what === 'side_values') {
    const raw = _sideValues[Number(i)];
    if (value) _sideMap[raw] = value; else delete _sideMap[raw];
  } else if (what === 'lot_sizes') {
    _lots[_lotKeys[Number(i)]] = value;
  } else if (what === 'row_order') {
    _orderTouched = true;
  } else if (what === 'quantity_unit') {
    _renderLots();
  } else if (what === 'contract_mode' || what === 'side_mode' || what === 'layout') {
    _renderLayout();
    _renderMap();
    _renderDates();
    _renderSideValues();
  } else if (_FIELDS.some(f => f[0] === what)) {
    _cols[what] = value === '' || value == null ? null : Number(value);
    // the order guessed from the old date / time column no longer holds
    if ((what === 'trade_date' || what === 'trade_time') && _inspect) _inspect.row_order_guess = 'unknown';
    // the date and buy/sell questions belonged to the old column; the next preview asks again
    if (what === 'trade_date' || what === 'expiry') { delete _dates[what]; _renderDates(); }
    if (what === 'side') { _sideValues = []; _sideMap = {}; _renderSideValues(); }
  }
}

// null = let the server guess from the confirmed date order
function _rowOrder() {
  if (_layout() === 'round_trip') return null;
  const guessed = _inspect.row_order_guess !== 'unknown' && !_val('ta-up-datefmt');
  if (!_orderTouched && !guessed) return null;
  return (_el('ta-up-order') || {}).checked ? 'newest_first' : 'oldest_first';
}

export function _buildMapping() {
  const mode = _mode();
  const sideMode = _sideMode();
  const columns = {};
  _FIELDS.forEach(f => { columns[f[0]] = _used(f) && _cols[f[0]] != null ? _cols[f[0]] : null; });
  const lots = {};
  Object.entries(_lots).forEach(([k, v]) => { const n = Number(v); if (Number.isInteger(n) && n > 0) lots[k] = n; });
  return {
    sheet: _inspect.sheet, header_row: _inspect.header_row, contract_mode: mode, columns, layout: _layout(),
    date_format: _layout() === 'fills' ? (_val('ta-up-datefmt') || null) : null,
    expiry_date_format: columns.expiry != null ? (_val('ta-up-expfmt') || null) : null,
    side_mode: sideMode, side_values: sideMode === 'column' ? { ..._sideMap } : {},
    quantity_unit: _val('ta-up-unit') || null, lot_sizes: lots,
    row_order: _rowOrder(),
  };
}

// ── preview and save ──────────────────────────────────────────────────────────

function _blockerText(b) {
  if (b.code === 'unit_not_confirmed') return 'Is quantity in units or lots?';
  if (b.code === 'date_format_required') {
    const a = ['trade_date', 'expiry'].map(k => _dates[k]).find(x => x && x.status !== 'resolved');
    return `Which way round are these dates? ${_dateExample(a)}`;
  }
  return b.message;
}

function _renderPreview(p) {
  _dates = p.date_analysis ? { ...p.date_analysis } : _dates;
  _renderDates();
  if (p.side_values) {
    _sideValues = p.side_values;
    _renderSideValues();
  }
  // the server lists only keys still missing: keep the earlier inputs so a typed value can be corrected
  _lotKeys = [...new Set([..._lotKeys, ...(p.lot_keys_needed || [])])].sort();
  _renderLots();
  const order = _el('ta-up-order');
  if (order && !_orderTouched && p.row_order) order.checked = p.row_order === 'newest_first';
  const c = p.counts || {};
  const list = items => items.length ? `<ul style="margin:4px 0 4px 18px;padding:0">${items.map(x => `<li>${_esc(x)}</li>`).join('')}</ul>` : '';
  const range = p.date_from ? `<div>${_esc(p.date_from)} → ${_esc(p.date_to)} · ${_esc((p.underlyings || []).join(', '))}</div>` : '';
  const roundTrip = p.layout === 'round_trip';
  const rows = (roundTrip ? p.round_trip_rows : p.rows) || [];
  const errors = p.errors || [];
  const shown = rows.length;
  const read = c.readable > 0 || c.rejected > 0;   // nothing read at all: say only what to fix
  setEl('ta-up-summary', (read ? `<div style="font-weight:700">${_esc(c.readable)} rows can be read. ${_esc(c.rejected)} rows cannot.</div>` : '')
    + range
    + `<div style="color:#dc2626">${list((p.blockers || []).map(_blockerText))}</div>`
    + `<div style="color:#b45309">${list((p.warnings || []).map(w => w.message))}</div>`
    + list((p.limitations || []).map(l => l.message))
    + (shown && shown < c.readable ? `<div class="kpi-sub">Showing ${_esc(shown)} of ${_esc(c.readable)} rows.</div>` : '')
    + (p.errors_truncated ? `<div class="kpi-sub">Showing ${_esc(errors.length)} of ${_esc(c.rejected)} unreadable rows.</div>` : ''));
  setEl('ta-up-errors-body', errors.map(e => _tr([_esc(e.row), _esc(_plain(e.field)), _esc(e.value), _esc(e.message)])).join(''));
  _show('ta-up-errors-wrap', errors.length > 0);
  const heads = roundTrip
    ? ['Row', 'Contract', 'Expiry', 'Buy/sell', 'Quantity (units)', 'Entry price', 'Exit price', 'P/L', 'Status']
    : ['Row', 'Contract', 'Expiry', 'Trade date', 'Time', 'Buy/sell', 'Quantity (units)', 'Price', 'Charges'];
  setEl('ta-up-rows-head', `<tr>${heads.map(h => `<th style="padding:6px 8px;text-align:left;font-weight:700;white-space:nowrap">${_esc(h)}</th>`).join('')}</tr>`);
  setEl('ta-up-rows-body', rows.map(r => _tr(roundTrip ? [
    _esc(r.row), _esc(r.symbol), _na(r.expiry_date || r.expiry_ym), _esc(r.side), _esc(r.quantity),
    _esc(r.entry_price), _na(r.exit_price), _na(r.pnl), _esc(_STATUS[r.status] || r.status),
  ] : [
    _esc(r.row), _esc(r.symbol), _na(r.expiry_date || r.expiry_ym), _esc(r.trade_date), _na(r.trade_time),
    _esc(r.trade_type), _esc(r.quantity), _esc(r.price), _na(r.charges),
  ])).join(''));
  _show('ta-up-rows-wrap', rows.length > 0);
  _show('ta-up-accept-row', c.rejected > 0);
  setEl('ta-up-accept-text', `Save without the ${_esc(c.rejected)} unreadable rows. Results may be wrong if they are part of your positions.`);
  const accept = _el('ta-up-accept');
  if (accept) accept.checked = false;
  _show('ta-up-preview', true);
}

function _form(mapping) {
  const fd = new FormData();
  fd.append('file', _file);
  fd.append('mapping', JSON.stringify(mapping));
  return fd;
}

export async function taUpPreview() {
  if (_busy || !_inspect) return;
  _msg('');
  _invalidate();
  const seq = _seq;
  const mapping = _buildMapping();
  _busy = true;
  _syncButtons();
  try {
    const out = await _req(`${_BASE}/preview`, 'POST', _form(mapping));
    if (seq !== _seq) return;
    _preview = { ...out, mapping };
    _renderPreview(out);
  } catch (e) {
    if (seq === _seq) _msg(e.message);
  } finally {
    if (seq === _seq) { _busy = false; _syncButtons(); }
  }
}

export async function taUpCommit() {
  if (_busy || !_preview) return;
  _msg('');
  const seq = _seq;
  const fd = _form(_preview.mapping);
  fd.append('preview_token', _preview.preview_token);
  fd.append('name', _val('ta-up-name'));
  fd.append('accept_rejected', String(!!(_el('ta-up-accept') || {}).checked));
  _busy = true;
  _syncButtons();
  try {
    const out = await _req(_BASE, 'POST', fd);
    if (out.status !== 'saved') {
      _msg(out.message);
    } else {
      _reset();
      await loadUploads();
      await taSrcChange(out.dataset.id);
      return;
    }
  } catch (e) {
    _msg(e.message);
  }
  if (seq === _seq) { _busy = false; _syncButtons(); }
}
