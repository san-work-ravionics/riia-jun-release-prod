// ── FnO Manoeuvre — value change of a month tile for a 100-point index move ──
// Each option leg's volatility is backed out of its current price (Black-Scholes, r = 6.5 %, as the
// server's delta units), then the leg is repriced 100 points up and down. A future moves 1 for 1.
// A leg without a price or an expiry date makes the tile's figure unknown; it is never estimated.

export const MOVE_PTS = 100;
const RISK_FREE = 0.065;

function _normCdf(x) {
  const k = 1 / (1 + 0.2316419 * Math.abs(x));
  const poly = k * (0.319381530 + k * (-0.356563782 + k * (1.781477937 + k * (-1.821255978 + k * 1.330274429))));
  const tail = Math.exp(-x * x / 2) / Math.sqrt(2 * Math.PI) * poly;
  return x >= 0 ? 1 - tail : tail;
}

function _price(type, spot, strike, years, vol) {
  const pv = strike * Math.exp(-RISK_FREE * years);
  if (vol <= 0) return type === 'CE' ? Math.max(0, spot - pv) : Math.max(0, pv - spot);
  const d1 = (Math.log(spot / strike) + (RISK_FREE + vol * vol / 2) * years) / (vol * Math.sqrt(years));
  const d2 = d1 - vol * Math.sqrt(years);
  return type === 'CE'
    ? spot * _normCdf(d1) - pv * _normCdf(d2)
    : pv * _normCdf(-d2) - spot * _normCdf(-d1);
}

// Volatility that reproduces the leg's price; 0 when the price is at or below its floor value.
function _impliedVol(type, spot, strike, years, price) {
  if (price <= _price(type, spot, strike, years, 0)) return 0;
  let lo = 0, hi = 5;
  for (let i = 0; i < 60; i++) {
    const mid = (lo + hi) / 2;
    if (_price(type, spot, strike, years, mid) > price) hi = mid; else lo = mid;
  }
  return (lo + hi) / 2;
}

function _legChange(p, spot, move, today) {
  const sign = p.side === 'Long' ? 1 : -1;
  if (p.type === 'FUT') return sign * p.qty * move;
  const strike = p.strike_val ?? p.strike;
  const expiry = Date.parse(p.expiry_date);
  if (!(strike > 0) || !(p.ltp > 0) || Number.isNaN(expiry)) return null;
  const years = Math.max((expiry - today) / 86400000, 0.5) / 365;   // half a day on expiry day
  const vol = _impliedVol(p.type, spot, strike, years, p.ltp);
  return sign * p.qty * (_price(p.type, spot + move, strike, years, vol) - _price(p.type, spot, strike, years, vol));
}

// { up, down } in rupees for +100 / −100 points, or null when any leg cannot be priced.
export function tileSensitivity(positions, spot, today = Date.now()) {
  if (!(spot > 0) || !positions.length) return null;
  const total = move => positions.reduce((sum, p) => {
    const change = sum == null ? null : _legChange(p, spot, move, today);
    return change == null ? null : sum + change;
  }, 0);
  const up = total(MOVE_PTS), down = total(-MOVE_PTS);
  return up == null || down == null ? null : { up, down };
}

// What the month is positioned for, from the two moves.
export function tileBias({ up, down }) {
  if (up > 0 && down > 0) return 'both_gain';
  if (up < 0 && down < 0) return 'both_lose';
  if (Math.abs(up - down) < 1) return 'flat';
  return up > down ? 'bull' : 'bear';
}
