"""F46 Phase 4 — kite_market_data: direct-Kite wrappers replacing the fno-margin-fetch client.

Exposes the same public API as the retired ``kite_middleware_client.py`` so all callers
can swap their import with no logic change.  Each function wraps ``KiteClient`` from
``rita.services.kite_client``.

``ClientResult.ok`` is ``True`` when ``reason is None``; ``body`` may still be ``None``
for empty responses.

``fetch_snapshot_status()`` is a stub — it always returns ``ok=False`` with
``reason="not_configured"`` because the middleware snapshot side-channel no longer exists.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Optional

import structlog

from rita.config import get_settings
from rita.services.kite_client import (
    REASON_KITE_ERROR,
)
from rita.services.kite_gateway_client import KiteGatewayClient

log = structlog.get_logger()

# ── CSV-snapshot constants (same values as the retired module so callers work) ─
PUT_CSV_FIELDS = ["as_of", "instrument", "spot", "expiry", "strike", "tradingsymbol", "bid", "ask", "ltp"]
PUT_CSV_RELPATH = Path("kite") / "put_premiums.csv"
_CSV_MAX_AGE_DAYS = 10
_MIN_DAYS_TO_EXPIRY = 20
# Instrument-name aliases used by Kite NFO master vs. RITA instrument ids.
# TATAMOTOR -> TMPV: after the Tata Motors demerger NSE moved its F&O to the
# underlying symbol TMPV (Tata Motors Passenger Vehicles) from 2025-10-24; lot size unchanged.
_NFO_NAME_ALIAS: dict[str, str] = {"MM": "M&M", "TATAMOTOR": "TMPV"}


# ── ClientResult ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ClientResult:
    """Outcome of a Kite market-data call: parsed body on success, else a failure reason."""

    body: Optional[dict[str, Any]]
    reason: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.reason is None


# ── Internal helpers ──────────────────────────────────────────────────────────

def _pick_expiry(contracts: list[dict[str, Any]], today: date) -> Optional[date]:
    expiries = sorted({c["expiry"] for c in contracts if c["expiry"] > today})
    if not expiries:
        return None
    for e in expiries:
        if (e - today).days >= _MIN_DAYS_TO_EXPIRY:
            return e
    return expiries[-1]


def _px(q: Optional[dict[str, Any]], side: str) -> Optional[float]:
    """Executable price: best ask (side='sell') when buying, best bid (side='buy') when selling."""
    if not isinstance(q, dict):
        return None
    depth = q.get("depth") or {}
    book = (depth.get(side) or [{}]) if isinstance(depth, dict) else [{}]
    p = book[0].get("price") if book and isinstance(book[0], dict) else None
    if isinstance(p, (int, float)) and p > 0:
        return float(p)
    ltp = q.get("last_price")
    return float(ltp) if isinstance(ltp, (int, float)) and ltp > 0 else None


# ── Public functions ──────────────────────────────────────────────────────────

def fetch_kite_quote(
    instrument_id: str,
    *,
    strike: Optional[float] = None,
    option_type: Optional[str] = None,
    quantity: Optional[int] = None,
    transaction_type: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Live spot quote + NFO lot size for instrument_id via the direct Kite client.

    Returns ``{"lot_size", "ltp", "bid", "ask"}`` (any value may be ``None``) when at least
    one leg succeeded, or ``None`` on complete failure.  Never raises.  The order parameters
    (``strike`` / ``option_type`` / ``quantity`` / ``transaction_type``) are accepted for call-site
    compatibility but unused — no per-order margin endpoint exists.
    """
    try:
        client = KiteGatewayClient.from_settings()
        cfg = get_settings().integrations
        sym = cfg.kite_index_quote_symbols.get(instrument_id, f"NSE:{instrument_id}")

        quote_result = client.quote([sym])
        instr_result = client.instruments_nfo()

        if not quote_result.ok and not instr_result.ok:
            return None

        # Lot size from NFO instrument list (all contracts for the underlying must agree).
        lot: Optional[int] = None
        if instr_result.ok and isinstance(instr_result.data, list):
            sizes = {
                row.get("lot_size")
                for row in instr_result.data
                if isinstance(row, dict) and row.get("name") == instrument_id
            }
            if len(sizes) == 1:
                s = next(iter(sizes))
                if isinstance(s, int) and not isinstance(s, bool) and s > 0:
                    lot = s

        ltp = bid = ask = None
        if quote_result.ok and isinstance(quote_result.data, dict):
            q = quote_result.data.get(sym)
            if isinstance(q, dict):
                ltp = q.get("last_price")
                depth = q.get("depth") or {}
                buy_b = (depth.get("buy") or [{}])[0] if isinstance(depth, dict) else {}
                sell_b = (depth.get("sell") or [{}])[0] if isinstance(depth, dict) else {}
                bid = buy_b.get("price") if isinstance(buy_b, dict) else None
                ask = sell_b.get("price") if isinstance(sell_b, dict) else None

        if lot is None and ltp is None:
            return None
        return {"lot_size": lot, "ltp": ltp, "bid": bid, "ask": ask}
    except Exception as exc:
        log.warning("kite_market_data.fetch_kite_quote_unexpected", instrument_id=instrument_id, error=str(exc))
        return None


def _fetch_option_premium(
    option_type: str,
    instrument_id: str,
    strike_pct: float,
    spread_width_pct: Optional[float] = None,
    today: Optional[date] = None,
) -> Optional[dict[str, Any]]:
    """Real option premium from Kite quotes for the contract nearest ``spot * (1 + strike_pct/100)``.

    ``option_type`` 'PE' = buy the put (pay the best ask); 'CE' = sell the call (receive the best bid).
    Returns ``{cost_pct, expiry, detail, spot, strike, symbol}`` or ``None`` when anything is
    unavailable. Never raises.
    """
    try:
        client = KiteGatewayClient.from_settings()
        cfg = get_settings().integrations
        today = today or date.today()
        name = _NFO_NAME_ALIAS.get(instrument_id, instrument_id)
        # Buying a put lifts the ask ('sell' book side); selling a call hits the bid ('buy' side).
        px_side = "sell" if option_type == "PE" else "buy"

        instr_result = client.instruments_nfo()
        if not instr_result.ok or not isinstance(instr_result.data, list):
            return None

        contracts: list[dict[str, Any]] = []
        for row in instr_result.data:
            if not isinstance(row, dict):
                continue
            if row.get("name") != name or row.get("instrument_type") != option_type:
                continue
            try:
                exp = date.fromisoformat(str(row["expiry"])[:10])
                strike_val = float(row["strike"])
            except (KeyError, TypeError, ValueError):
                continue
            sym = row.get("tradingsymbol")
            if sym:
                contracts.append({"expiry": exp, "strike": strike_val, "symbol": sym})

        if not contracts:
            return None

        expiry = _pick_expiry(contracts, today)
        if expiry is None:
            return None

        spot_sym = cfg.kite_index_quote_symbols.get(instrument_id, f"NSE:{name}")
        spot_result = client.quote([spot_sym])
        if not spot_result.ok or not isinstance(spot_result.data, dict):
            return None
        spot_q = spot_result.data.get(spot_sym)
        spot_val = spot_q.get("last_price") if isinstance(spot_q, dict) else None
        spot = float(spot_val) if isinstance(spot_val, (int, float)) and spot_val > 0 else None
        if not spot:
            return None

        def nearest(target: float) -> Optional[dict[str, Any]]:
            legs = [c for c in contracts if c["expiry"] == expiry and c.get("symbol")]
            return min(legs, key=lambda c: abs(c["strike"] - target)) if legs else None

        buy_leg = nearest(spot * (1.0 + strike_pct / 100.0))
        sell_leg = (
            nearest(spot * (1.0 + (strike_pct - spread_width_pct) / 100.0))
            if spread_width_pct and option_type == "PE" else None
        )
        if buy_leg is None:
            return None
        if spread_width_pct and option_type == "PE" and (sell_leg is None or sell_leg["strike"] >= buy_leg["strike"]):
            return None

        keys = [f"NFO:{buy_leg['symbol']}"] + ([f"NFO:{sell_leg['symbol']}"] if sell_leg else [])
        opt_result = client.quote(keys)
        if not opt_result.ok or not isinstance(opt_result.data, dict):
            return None

        data = opt_result.data
        buy_px = _px(data.get(keys[0]), px_side)
        if buy_px is None:
            return None
        net = buy_px
        detail = f"Zerodha {buy_leg['symbol']} @ {buy_px:g}"
        if sell_leg:
            sell_px = _px(data.get(keys[1]), "buy")
            if sell_px is None:
                return None
            net = buy_px - sell_px
            detail += f" − {sell_leg['symbol']} @ {sell_px:g}"
        return {
            "cost_pct": round(net / spot * 100.0, 3),
            "expiry": expiry.isoformat(),
            "detail": f"{detail} (expiry {expiry.isoformat()})",
            "spot": spot,
            "strike": buy_leg["strike"],
            "symbol": buy_leg["symbol"],
            "price": round(net, 2),   # option premium per unit, in the contract's currency (INR)
        }
    except Exception as exc:
        log.warning("kite_market_data.fetch_option_premium_unexpected", instrument_id=instrument_id,
                    option_type=option_type, error=str(exc))
        return None


def fetch_put_premium(
    instrument_id: str,
    strike_pct: float,
    spread_width_pct: Optional[float] = None,
    today: Optional[date] = None,
) -> Optional[dict[str, Any]]:
    """Real put-hedge cost (buy at the ask) from Kite option quotes. Never raises."""
    return _fetch_option_premium("PE", instrument_id, strike_pct, spread_width_pct, today)


def fetch_call_premium(
    instrument_id: str,
    strike_pct: float,
    today: Optional[date] = None,
) -> Optional[dict[str, Any]]:
    """Real covered-call premium received (sell at the bid) from Kite quotes. ``strike_pct`` is
    positive for an OTM call (+5.3 -> strike nearest spot * 1.053). Never raises."""
    return _fetch_option_premium("CE", instrument_id, strike_pct, None, today)


def _premium_from_csv(
    option_type: str,
    instrument_id: str,
    strike_pct: float,
    spread_width_pct: Optional[float] = None,
    path: Optional[Path] = None,
    today: Optional[date] = None,
) -> Optional[dict[str, Any]]:
    """Same pricing as the live helpers, from the deployed CSV snapshot (prod has no Kite session).

    Only rows whose tradingsymbol ends with ``option_type`` ('PE'/'CE') are used. Uses the snapshot's
    own spot so the % is self-consistent. ``None`` when the file/instrument/side is missing, the
    snapshot is older than ``_CSV_MAX_AGE_DAYS``, or its expiry has passed.
    """
    try:
        if path is None:
            path = Path(get_settings().data.input_dir) / PUT_CSV_RELPATH
        if not path.exists():
            return None
        today = today or date.today()
        legs: list[dict[str, Any]] = []
        with path.open(newline="") as fh:
            for r in csv.DictReader(fh):
                if r.get("instrument") != instrument_id:
                    continue
                if not str(r.get("tradingsymbol", "")).endswith(option_type):
                    continue
                try:
                    legs.append({
                        "as_of": date.fromisoformat(r["as_of"]),
                        "expiry": date.fromisoformat(r["expiry"]),
                        "spot": float(r["spot"]),
                        "strike": float(r["strike"]),
                        "symbol": r["tradingsymbol"],
                        "bid": float(r["bid"]) if r.get("bid") not in (None, "") else None,
                        "ask": float(r["ask"]) if r.get("ask") not in (None, "") else None,
                        "ltp": float(r["ltp"]) if r.get("ltp") not in (None, "") else None,
                    })
                except (KeyError, ValueError):
                    continue
        if not legs:
            return None
        as_of, expiry, spot = legs[0]["as_of"], legs[0]["expiry"], legs[0]["spot"]
        if (today - as_of).days > _CSV_MAX_AGE_DAYS or expiry <= today:
            return None

        def nearest(target: float) -> dict[str, Any]:
            return min(legs, key=lambda c: abs(c["strike"] - target))

        buy = nearest(spot * (1.0 + strike_pct / 100.0))
        if option_type == "PE":
            buy_px = buy["ask"] if buy["ask"] else buy["ltp"]
            basis = "last traded" if buy["bid"] == buy["ask"] == buy["ltp"] else "ask"
        else:   # CE: premium received for the short call -> best bid
            buy_px = buy["bid"] if buy["bid"] else buy["ltp"]
            basis = "last traded" if buy["bid"] == buy["ask"] == buy["ltp"] else "bid"
        if not buy_px:
            return None
        net, detail = buy_px, f"Zerodha snapshot {as_of.isoformat()} ({basis}): {buy['symbol']} @ {buy_px:g}"
        if spread_width_pct and option_type == "PE":
            sell = nearest(spot * (1.0 + (strike_pct - spread_width_pct) / 100.0))
            sell_px = sell["bid"] if sell["bid"] else sell["ltp"]
            if not sell_px or sell["strike"] >= buy["strike"]:
                return None
            net -= sell_px
            detail += f" − {sell['symbol']} @ {sell_px:g}"
        return {
            "cost_pct": round(net / spot * 100.0, 3),
            "expiry": expiry.isoformat(),
            "detail": f"{detail} (expiry {expiry.isoformat()})",
            "spot": spot,
            "as_of": as_of.isoformat(),
            "strike": buy["strike"],
            "symbol": buy["symbol"],
            "price": round(net, 2),   # option premium per unit, in the contract's currency (INR)
        }
    except Exception as exc:
        log.warning("kite_market_data.premium_csv_unexpected", instrument_id=instrument_id,
                    option_type=option_type, error=str(exc))
        return None


def put_premium_from_csv(
    instrument_id: str,
    strike_pct: float,
    spread_width_pct: Optional[float] = None,
    path: Optional[Path] = None,
    today: Optional[date] = None,
) -> Optional[dict[str, Any]]:
    """Put-hedge cost (ask) from the deployed snapshot CSV."""
    return _premium_from_csv("PE", instrument_id, strike_pct, spread_width_pct, path, today)


def call_premium_from_csv(
    instrument_id: str,
    strike_pct: float,
    path: Optional[Path] = None,
    today: Optional[date] = None,
) -> Optional[dict[str, Any]]:
    """Covered-call premium received (bid) from the deployed snapshot CSV."""
    return _premium_from_csv("CE", instrument_id, strike_pct, None, path, today)


# ── Snapshot producer (puts + calls) — run locally via scripts/fetch_kite_option_premiums.py ──

_CHAIN_BAND = 0.15          # keep strikes within ±15% of spot (the advisor's 1-sigma strike is capped at 15%)
_QUOTE_CHUNK = 200


def _quote_bisect(client: Any, keys: list[str], out: dict[str, Any]) -> None:
    """Quote ``keys`` into ``out``; when a batch is rejected (one bad symbol fails the whole
    request), split it in half until the bad symbol is isolated and skipped."""
    if not keys:
        return
    res = client.quote(keys)
    if res.ok and isinstance(res.data, dict):
        out.update(res.data)
        return
    if len(keys) == 1:
        return
    mid = len(keys) // 2
    _quote_bisect(client, keys[:mid], out)
    _quote_bisect(client, keys[mid:], out)


def fetch_option_chain(instrument_id: str, today: Optional[date] = None) -> list[dict[str, Any]]:
    """PE + CE ladder (nearest >=20-day expiry, strikes within ±15% of spot) with bid/ask/ltp.

    Rows match ``PUT_CSV_FIELDS``. Empty list when Kite is unavailable. Never raises.
    """
    try:
        client = KiteGatewayClient.from_settings()
        cfg = get_settings().integrations
        today = today or date.today()
        name = _NFO_NAME_ALIAS.get(instrument_id, instrument_id)
        instr = client.instruments_nfo()
        if not instr.ok or not isinstance(instr.data, list):
            return []
        contracts: list[dict[str, Any]] = []
        for row in instr.data:
            if not isinstance(row, dict) or row.get("name") != name:
                continue
            if row.get("instrument_type") not in ("PE", "CE"):
                continue
            try:
                exp = date.fromisoformat(str(row["expiry"])[:10])
                strike_val = float(row["strike"])
            except (KeyError, TypeError, ValueError):
                continue
            if row.get("tradingsymbol"):
                contracts.append({"expiry": exp, "strike": strike_val, "symbol": row["tradingsymbol"]})
        expiry = _pick_expiry(contracts, today) if contracts else None
        if expiry is None:
            return []
        spot_sym = cfg.kite_index_quote_symbols.get(instrument_id, f"NSE:{name}")
        sq = client.quote([spot_sym])
        sd = sq.data.get(spot_sym) if sq.ok and isinstance(sq.data, dict) else None
        spot = sd.get("last_price") if isinstance(sd, dict) else None
        if not isinstance(spot, (int, float)) or spot <= 0:
            return []
        legs = [c for c in contracts if c["expiry"] == expiry
                and spot * (1 - _CHAIN_BAND) <= c["strike"] <= spot * (1 + _CHAIN_BAND)]
        rows: list[dict[str, Any]] = []
        quotes: dict[str, Any] = {}
        for i in range(0, len(legs), _QUOTE_CHUNK):
            _quote_bisect(client, [f"NFO:{c['symbol']}" for c in legs[i:i + _QUOTE_CHUNK]], quotes)
        for c in legs:
            q = quotes.get(f"NFO:{c['symbol']}")
            if not isinstance(q, dict):
                continue
            depth = q.get("depth") or {}
            bid = ((depth.get("buy") or [{}])[0] or {}).get("price") if isinstance(depth, dict) else None
            ask = ((depth.get("sell") or [{}])[0] or {}).get("price") if isinstance(depth, dict) else None
            ltp = q.get("last_price")
            if not (bid or ask or ltp):
                continue
            rows.append({
                "as_of": today.isoformat(), "instrument": instrument_id, "spot": float(spot),
                "expiry": expiry.isoformat(), "strike": c["strike"], "tradingsymbol": c["symbol"],
                "bid": bid or "", "ask": ask or "", "ltp": ltp or "",
            })
        rows.sort(key=lambda r: (r["tradingsymbol"][-2:], r["strike"]))
        return rows
    except Exception as exc:
        log.warning("kite_market_data.fetch_option_chain_unexpected", instrument_id=instrument_id, error=str(exc))
        return []


def write_option_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    """Write snapshot rows (``PUT_CSV_FIELDS`` columns) to ``path``, creating parent dirs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=PUT_CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)


def fetch_live_orders() -> ClientResult:
    """Today's Kite orders via the gateway client (current trading day only)."""
    result = KiteGatewayClient.from_settings().orders()
    if result.ok:
        return ClientResult(body={"success": True, "data": result.data})
    return ClientResult(body=None, reason=result.reason)


def fetch_live_trades(snapshot: bool = False) -> ClientResult:
    """Today's Kite trades via the gateway client.

    The ``snapshot`` parameter is accepted for call-site compatibility; the middleware
    snapshot side-channel no longer exists so it has no effect.
    """
    result = KiteGatewayClient.from_settings().trades()
    if result.ok:
        return ClientResult(body={"success": True, "data": result.data})
    return ClientResult(body=None, reason=result.reason)


def fetch_live_positions() -> ClientResult:
    """Today's Kite positions via the gateway client."""
    result = KiteGatewayClient.from_settings().positions()
    if result.ok:
        return ClientResult(body={"success": True, "data": result.data})
    return ClientResult(body=None, reason=result.reason)


def fetch_instrument_master_nfo() -> ClientResult:
    """NFO option master for the configured underlyings (CE+PE), keyed by tradingsymbol.

    ``body`` = ``{tradingsymbol: {name, expiry(date), strike, instrument_type, lot_size}}``.
    Fetched via the gateway client.
    """
    names = set(get_settings().trade_analysis.underlyings)
    result = KiteGatewayClient.from_settings().instruments_nfo(names=sorted(names), option_only=True)
    if not result.ok or not isinstance(result.data, list):
        return ClientResult(body=None, reason=result.reason or REASON_KITE_ERROR)
    out: dict[str, dict[str, Any]] = {}
    for inst in result.data:
        if not isinstance(inst, dict) or inst.get("name") not in names:
            continue
        if inst.get("instrument_type") not in ("CE", "PE"):
            continue
        try:
            exp = date.fromisoformat(str(inst["expiry"])[:10])
            strike_v = float(inst["strike"])
        except (KeyError, TypeError, ValueError):
            continue
        sym = inst.get("tradingsymbol")
        if not sym:
            continue
        lot = inst.get("lot_size")
        out[sym] = {
            "name": inst["name"],
            "expiry": exp,
            "strike": strike_v,
            "instrument_type": inst["instrument_type"],
            "lot_size": lot if isinstance(lot, int) and not isinstance(lot, bool) and lot > 0 else None,
        }
    return ClientResult(body=out)


def fetch_snapshot_status() -> ClientResult:
    """Stub — the middleware snapshot side-channel no longer exists.

    Always returns ``ok=False, reason="not_configured"``.  Callers that guard on
    ``snapshot.body is not None`` will treat this as "unavailable", which is correct.
    """
    return ClientResult(body=None, reason="not_configured")
