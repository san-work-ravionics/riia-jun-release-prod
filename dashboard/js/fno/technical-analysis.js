// ── FnO Technical Analysis — intraday (5 / 15 / 30 / 60 minute) ──
import { t } from '../shared/i18n.js';
import { api } from './api.js';
import { setEl } from '../shared/utils.js';
import { renderTaPanels, markTaPanel, renderTaCharts, destroyTaCharts } from '../shared/ta-render.js';
import { renderGeoPanels, markGeoInstrument } from '../shared/geo-panels.js';

const _SCREENS = [
  { timeframe: '5minute',  title: 'ta.screen_5m' },
  { timeframe: '15minute', title: 'ta.screen_15m' },
  { timeframe: '30minute', title: 'ta.screen_30m' },
  { timeframe: '60minute', title: 'ta.screen_60m' },
];
const _STORE = 'fnoTaInstrument';   // own key: never the RITA or server active instrument
const _DEFAULT = 'NIFTY';
const _PREFIX = 'chart-fta';

let _timeframe = '5minute'; // whose plots are shown
let _data = null;           // last response; panel clicks do not refetch
let _request = 0;           // drops late responses after a quick instrument switch

function _getInstrument() {
  return (localStorage.getItem(_STORE) || _DEFAULT).toUpperCase();
}

function _markInstrument(inst) {
  const panels = document.getElementById('fta-geo-panels');
  if (panels) markGeoInstrument(panels, inst);
}

// x-axis: the day of the month where a new day starts (month name on a new month).
function _xTick(dates) {
  return i => {
    const date = dates[i];
    if (i === 0 || !date) return undefined;
    const day = date.slice(0, 10);
    if (day !== dates[i - 1].slice(0, 10)) {
      if (day.slice(0, 7) === dates[i - 1].slice(0, 7)) return String(Number(day.slice(8)));
      return new Date(`${day}T00:00:00`).toLocaleString('en-GB', { month: 'short' });
    }
    return undefined;
  };
}

function _renderCharts() {
  const panel = _data?.timeframes?.find(p => p.interval === _timeframe);
  renderTaCharts(panel?.rows || [], { prefix: _PREFIX, xTick: _xTick, atrDecimals: 2 });
}

function _selectTimeframe(timeframe) {
  _timeframe = timeframe;
  const el = document.getElementById('fta-commentary');
  if (el) markTaPanel(el, _timeframe);
  _renderCharts();
}

// Message in place of the commentary panels; charts cleared.
function _showMessage(text) {
  _data = null;
  const el = document.getElementById('fta-commentary');
  if (el) el.textContent = text;
  destroyTaCharts(_PREFIX);
}

// Tiles show the live Zerodha price, never the saved daily close; "—" without a quote.
async function _loadPrices() {
  let prices = {};
  try {
    prices = (await api('/api/v1/experience/fno/technical-analysis/prices'))?.prices || {};
  } catch (e) {
    prices = {};
  }
  document.querySelectorAll('#fta-geo-panels [data-id]').forEach(tile => {
    const price = prices[tile.dataset.id];
    const value = tile.querySelector('.kpi-value');
    if (value) value.textContent = price != null ? price.toFixed(2) : '—';
  });
}

function _showFetched(iso) {
  const at = iso ? new Date(iso).toLocaleTimeString('en-GB') : '—';
  setEl('fta-last-fetched', `Last fetched: ${at}`);
}

async function _loadData(refresh = false) {
  const request = ++_request;
  const inst = _getInstrument();
  setEl('fta-commentary-title', '');
  _showFetched(null);
  _showMessage('Loading…');

  let data;
  try {
    data = await api(`/api/v1/experience/fno/technical-analysis?instrument=${encodeURIComponent(inst)}${refresh ? '&refresh=true' : ''}`);
  } catch (e) {
    if (request !== _request) return;
    if (e.status === 404 && inst !== _DEFAULT) {   // stale saved instrument
      localStorage.setItem(_STORE, _DEFAULT);
      _markInstrument(_DEFAULT);
      return _loadData(refresh);
    }
    _showMessage(e.message || '—');
    return;
  }
  if (request !== _request || !data) return;
  if (!data.available) { _showMessage(data.message || '—'); return; }

  _data = data;
  _showFetched(data.fetched_at);
  setEl('fta-commentary-title', `${t('ta.commentary_header')}${data.instrument}`);
  const el = document.getElementById('fta-commentary');
  if (!el) return;
  const results = _SCREENS.map(s => data.timeframes.find(p => p.interval === s.timeframe) || null);
  renderTaPanels(el, _SCREENS, results, _timeframe, _selectTimeframe);
  _renderCharts();
}

export async function loadFnoTechnical() {
  await Promise.all([
    renderGeoPanels({
      containerId: 'fta-geo-panels', activeId: _getInstrument(),
      onSelect: 'ftaSelectInstrument', region: 'India',
    }).then(() => { _markInstrument(_getInstrument()); return _loadPrices(); }),
    _loadData(),
  ]);
}

export function ftaSelectInstrument(id) {
  localStorage.setItem(_STORE, id);
  _markInstrument(id);
  _loadData();
}

export function ftaRefresh() {
  _loadPrices();
  _loadData(true);
}
