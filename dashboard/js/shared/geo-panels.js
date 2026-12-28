// ── Instrument tiles by region (geography overview) — RITA and FnO ──
import { apiBase } from './api.js';

const _GEO_REGION_NAMES = { India: 'India', US: 'United States', EU: 'Europe' };
const _GEO_INST_NAMES  = { 'Dow Jones Industrial Average': 'Dow Jones', 'Nasdaq Composite': 'Nasdaq' };

function _geoKpiClass(signal) {
  if (signal === 'bullish') return 'pos';
  if (signal === 'bearish') return 'neg';
  return 'neu';
}

/** Highlight the tile of instrument `id`. */
export function markGeoInstrument(container, id) {
  container.querySelectorAll('.geo-kpi').forEach(el =>
    el.classList.toggle('geo-kpi-active', el.dataset.id === id)
  );
}

/**
 * containerId: host element. activeId: highlighted instrument.
 * onSelect: name of the window function a tile click calls. region: show only that region.
 */
export async function renderGeoPanels({ containerId, activeId, onSelect, region = null }) {
  const container = document.getElementById(containerId);
  if (!container) return;
  try {
    const res = await fetch(apiBase() + '/api/v1/experience/rita/geography-overview');
    if (!res.ok) throw new Error(res.statusText);
    const data = await res.json();
    const regions = (data.regions || []).filter(r => !region || r.region === region);
    if (!regions.length) {
      container.innerHTML = '<div class="card"><div class="empty">No geography data configured</div></div>';
      return;
    }
    container.innerHTML = regions.map(r => {
      const label = _GEO_REGION_NAMES[r.region] || r.region;
      const instruments = r.instruments || [];
      if (!instruments.length) return '';
      return `
        <div class="card">
          <div class="card-hdr">
            <span class="card-title">${label}</span>
          </div>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(80px,1fr));gap:6px;padding:4px 0">
            ${instruments.map(i => `
              <div class="kpi geo-kpi${i.id === activeId ? ' geo-kpi-active' : ''}"
                   style="padding:5px 6px" data-id="${i.id}"
                   onclick="${onSelect}('${i.id}')">
                <div class="kpi-label" style="font-size:10px;font-weight:600;line-height:1.3;min-height:2.6em">${_GEO_INST_NAMES[i.name] || i.name}</div>
                <div class="kpi-value ${_geoKpiClass(i.signal)}" style="font-size:13px">${i.close != null ? i.close.toFixed(2) : '—'}</div>
                <div class="kpi-delta" style="font-size:10px">${i.signal.charAt(0).toUpperCase() + i.signal.slice(1)}</div>
              </div>
            `).join('')}
          </div>
        </div>
      `;
    }).filter(Boolean).join('');
  } catch (e) {
    container.innerHTML = '<div class="card"><div class="empty">—</div></div>';
  }
}
