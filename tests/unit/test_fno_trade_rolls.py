"""F57 Roll ledger — pure-module tests (fixtures built in code; invented symbols and round numbers)."""
from __future__ import annotations

import pytest

from rita.config import TradeAnalysisSettings
from rita.services import fno_trade_analytics as an
from rita.services import fno_trade_rolls as rl
from tests.unit.f42_p3_helpers import D, cfg, ctx, fill, spot

A = dict(symbol="NIFTYAAA", strike=24000.0)
B = dict(symbol="NIFTYBBB", strike=24100.0)
C = dict(symbol="NIFTYCCC", strike=24200.0)
LATER = dict(symbol="NIFTYLATE", strike=24000.0, expiry="2026-11-24")
LATER_UP = dict(symbol="NIFTYLATEUP", strike=24100.0, expiry="2026-11-24")
DAY = "2026-10-01"


def _periods(total=90.0, turnover=2700.0):
    return [an.ChargePeriod(D("2026-10-01"), D("2026-10-31"), total, turnover)]


def _run(fills, periods=None, c=None, **kw):
    x = ctx(fills, c=c or cfg(roll_min_chains=1), **kw)
    return rl.detect_rolls(x, _periods() if periods is None else periods)


def _roll_up_book():
    return [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A),
            fill("buy", 100, 9.0, DAY, "10:02", **B)]


def test_roll_up_long_ce_with_costs_and_open_last_leg():
    out = _run(_roll_up_book())
    assert out["available"] and out["verdict"]["chains"] == 1 and out["verdict"]["rolls"] == 1
    ch = out["chains"][0]
    assert ch["roll_types"] == ["roll_up"] and ch["side"] == "long" and ch["n_legs"] == 2
    assert ch["realised_closed_legs"] == -200.0
    assert ch["last_leg_status"] == "open_marked" and ch["still_open"] and ch["last_leg_pnl"] == 0.0
    assert ch["charges_est"] == 90.0 and ch["net_after_costs"] == -290.0
    assert ch["charges_estimated"] is True and ch["charges_complete"] is True
    assert ch["legs"][1]["roll_type"] == "roll_up" and ch["legs"][1]["strike_change"] == 100.0
    assert ch["legs"][1]["gap_minutes"] == 2.0 and ch["legs"][0]["leg_pnl"] == -200.0
    assert out["verdict"]["code"] == "rolls_hurt" and out["verdict"]["has_estimate"] is True


def test_roll_down_short_pe_and_side():
    f = [fill("sell", 50, 20.0, DAY, "09:30", itype="PE", **A), fill("buy", 50, 25.0, DAY, "10:00", itype="PE", **A),
         fill("sell", 50, 30.0, DAY, "10:01", itype="PE", symbol="NIFTYDOWN", strike=23900.0)]
    out = _run(f)
    ch = out["chains"][0]
    assert ch["side"] == "short" and ch["itype"] == "PE" and ch["roll_types"] == ["roll_down"]
    assert ch["realised_closed_legs"] == -250.0     # short: sold 20, bought back 25 on 50 units


def test_roll_out_and_roll_out_up_and_both_subtotal():
    out = _run([fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 12.0, DAY, "10:00", **A),
                fill("buy", 100, 11.0, DAY, "10:01", **LATER)])
    assert out["chains"][0]["roll_types"] == ["roll_out"] and out["chains"][0]["legs"][1]["expiry_days_change"] == 28
    out2 = _run([fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 12.0, DAY, "10:00", **A),
                 fill("buy", 100, 11.0, DAY, "10:01", **LATER_UP)])
    assert out2["chains"][0]["roll_types"] == ["roll_out_up"]
    rows = {r["key"]: r for r in out2["totals"]}
    assert [r["key"] for r in out2["totals"]] == ["roll_up", "roll_down", "roll_out", "roll_out_up", "roll_out_down",
                                                  "both", "all"]
    assert rows["both"]["rolls"] == 1 and rows["both"]["subtotal"] is True
    assert rows["all"]["rolls"] == 1 and rows["all"]["net_pnl"] == rows["roll_out_up"]["net_pnl"]   # both not added


def test_open_before_close_is_a_roll_and_other_row_for_earlier_expiry():
    out = _run([fill("buy", 100, 10.0, DAY, "09:30", **A), fill("buy", 100, 9.0, DAY, "10:00", **B),
                fill("sell", 100, 12.0, DAY, "10:03", **A)])
    assert out["chains"][0]["roll_types"] == ["roll_up"]
    out2 = _run([fill("buy", 100, 10.0, DAY, "09:30", **LATER), fill("sell", 100, 12.0, DAY, "10:00", **LATER),
                 fill("buy", 100, 11.0, DAY, "10:01", **A)])
    keys = [r["key"] for r in out2["totals"]]
    assert "other" in keys and keys[-1] == "all"
    assert {r["key"]: r for r in out2["totals"]}["other"]["rolls"] == 1


@pytest.mark.parametrize("fills", [
    # outside the 15 minute window
    [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A), fill("buy", 100, 9.0, DAY, "10:30", **B)],
    # opened side differs (long closed, short opened)
    [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A), fill("sell", 100, 9.0, DAY, "10:01", **B)],
    # other underlying
    [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A),
     fill("buy", 100, 9.0, DAY, "10:01", underlying="BANKNIFTY", **B)],
    # other option type
    [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A), fill("buy", 100, 9.0, DAY, "10:01", itype="PE", **B)],
    # same symbol re-entered is not a roll
    [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A), fill("buy", 100, 9.0, DAY, "10:01", **A)],
])
def test_not_a_roll(fills):
    out = _run(fills)
    assert out["verdict"]["code"] == "no_rolls" and out["chains"] == []
    assert [r["rolls"] for r in out["totals"]] == [0] * len(out["totals"]) and out["totals"][-1]["key"] == "all"


def test_chain_of_two_rolls_with_closed_last_leg_measured():
    f = _roll_up_book() + [fill("sell", 100, 10.0, DAY, "10:20", **B), fill("buy", 100, 7.0, DAY, "10:21", **C),
                           fill("sell", 100, 12.0, DAY, "11:00", **C)]
    out = _run(f, periods=_periods(90.0, 100000.0))
    assert out["verdict"]["chains"] == 1 and out["verdict"]["rolls"] == 2
    ch = out["chains"][0]
    assert ch["n_rolls"] == 2 and ch["n_legs"] == 3 and ch["roll_types"] == ["roll_up", "roll_up"]
    assert ch["realised_closed_legs"] == -200.0 + 100.0
    assert ch["last_leg_status"] == "closed_measured" and ch["last_leg_pnl"] == 500.0 and not ch["still_open"]
    turnover = 1000 + 800 + 900 + 1000 + 700 + 1200
    assert ch["charges_est"] == round(90.0 / 100000.0 * turnover, 2)
    assert ch["net_after_costs"] == round(-100.0 + 500.0 - 90.0 / 100000.0 * turnover, 2)
    assert [leg["leg_pnl_kind"] for leg in ch["legs"]] == ["measured", "measured", "measured"]
    assert ch["legs"][2]["close_px"] == 12.0


def test_two_separate_chains_sorted_worst_first():
    f = _roll_up_book() + [fill("sell", 100, 9.0, "2026-10-02", "09:30", **B)]
    f += [fill("buy", 100, 10.0, "2026-10-05", "09:30", **A), fill("sell", 100, 15.0, "2026-10-05", "10:00", **A),
          fill("buy", 100, 14.0, "2026-10-05", "10:01", **B), fill("sell", 100, 16.0, "2026-10-05", "11:00", **B)]
    out = _run(f, periods=_periods(0.0, 1e9))
    nets = [c["net_after_costs"] for c in out["chains"]]
    assert len(nets) == 2 and nets == sorted(nets)
    assert out["verdict"]["chains_won"] + out["verdict"]["chains_lost"] == 2


def test_partial_quantity_and_mismatch_flag():
    f = [fill("buy", 150, 10.0, DAY, "09:30", **A), fill("sell", 150, 8.0, DAY, "10:00", **A),
         fill("buy", 75, 9.0, DAY, "10:01", **B)]
    out = _run(f)
    ch = out["chains"][0]
    assert out["qty_mismatch_rolls"] == 1 and ch["qty_mismatch"] is True
    assert ch["realised_closed_legs"] == -150.0      # 75 of the 150 closed units
    assert ch["legs"][1]["qty"] == 75


def test_one_close_feeds_two_partial_opens_without_double_use():
    f = [fill("buy", 150, 10.0, DAY, "09:30", **A), fill("sell", 150, 8.0, DAY, "10:00", **A),
         fill("buy", 75, 9.0, DAY, "10:01", **B), fill("buy", 75, 9.0, DAY, "10:02", **C)]
    out = _run(f)
    assert out["verdict"]["rolls"] == 2 and out["verdict"]["chains"] == 2
    assert sum(c["realised_closed_legs"] for c in out["chains"]) == -300.0     # not counted twice


def test_no_timestamps_is_unavailable():
    f = [fill("buy", 100, 10.0, DAY, None, **A), fill("sell", 100, 8.0, DAY, None, **A), fill("buy", 100, 9.0, DAY, None, **B)]
    out = _run(f)
    assert out["available"] is False and out["reason"] == "no_timestamps"


def test_charges_unavailable_falls_back_to_gross():
    out = _run(_roll_up_book(), periods=[])
    ch = out["chains"][0]
    assert out["charges_available"] is False and ch["charges_est"] is None
    assert ch["net_after_costs"] == -200.0 and out["verdict"]["charges_est"] is None
    assert all(r["charges_est"] is None for r in out["totals"])


def test_fill_outside_charge_period_marks_incomplete():
    out = _run(_roll_up_book(), periods=[an.ChargePeriod(D("2026-09-01"), D("2026-09-30"), 90.0, 2700.0)])
    assert out["chains"][0]["charges_complete"] is False and out["charges_complete"] is False


def test_verdict_codes():
    assert _run([fill("buy", 100, 10.0, DAY, "09:30", **A)])["verdict"]["code"] == "no_rolls"
    assert _run(_roll_up_book(), c=cfg())["verdict"]["code"] == "insufficient_sample"     # 1 chain < roll_min_chains=3
    helped = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 15.0, DAY, "10:00", **A),
              fill("buy", 100, 14.0, DAY, "10:01", **B), fill("sell", 100, 16.0, DAY, "11:00", **B)]
    assert _run(helped, periods=_periods(0.0, 1e9))["verdict"]["code"] == "rolls_helped"
    flat = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 10.0, DAY, "10:00", **A),
            fill("buy", 100, 10.0, DAY, "10:01", **B), fill("sell", 100, 10.0, DAY, "11:00", **B)]
    assert _run(flat, periods=_periods(0.0, 1e9))["verdict"]["code"] == "break_even"


def test_totals_win_loss_rate_and_scratch():
    out = _run(_roll_up_book())
    up = {r["key"]: r for r in out["totals"]}["roll_up"]
    assert up["losses"] == 1 and up["wins"] == 0 and up["win_rate"] == 0.0
    # charges of the roll's two fills only (800 + 900 of 2700 turnover)
    assert up["charges_est"] == round(90.0 / 2700.0 * 1700, 2) and up["net_pnl"] == round(-200.0 - 90.0 / 2700.0 * 1700, 2)
    assert {r["key"]: r for r in out["totals"]}["all"]["rolls"] == 1


def test_cross_day_chain_only_when_enabled():
    f = _roll_up_book() + [fill("sell", 100, 10.0, "2026-10-02", "10:00", **B), fill("buy", 100, 7.0, "2026-10-02", "10:01", **C)]
    same_day = _run(f, c=cfg(roll_min_chains=1))
    assert same_day["verdict"]["chains"] == 2
    cross = _run(f, c=cfg(roll_min_chains=1, roll_cross_day=True))
    assert cross["verdict"]["chains"] == 1 and cross["chains"][0]["n_rolls"] == 2
    idle = _run(f, c=cfg(roll_min_chains=1, roll_cross_day=True, roll_chain_max_idle_days=0))
    assert idle["verdict"]["chains"] == 2


def test_spot_move_uses_daily_closes_and_is_null_without_series():
    sp = spot(NIFTY=[("2026-09-30", 24000.0), (DAY, 23760.0)])
    out = _run(_roll_up_book(), sp=sp)
    leg = out["chains"][0]["legs"][1]
    assert leg["spot_at_roll"] == 23760.0 and leg["spot_move_pct"] == -1.0
    assert leg["spot_move_basis"] == "prev_close_to_roll_day_close"
    none = _run(_roll_up_book())["chains"][0]["legs"][1]
    assert none["spot_at_roll"] is None and none["spot_move_pct"] is None


def test_still_open_unmarked_when_price_is_stale():
    f = _roll_up_book() + [fill("buy", 10, 5.0, "2026-10-20", "10:00", symbol="NIFTYZZZ", strike=25000.0, itype="PE")]
    out = _run(f, date_to="2026-10-25")
    ch = out["chains"][0]
    assert ch["last_leg_status"] == "open_unmarked" and ch["last_leg_pnl"] is None and ch["estimated"] is True
    assert ch["net_after_costs"] == -290.0


def test_expiry_estimate_closes_the_last_leg_as_estimate():
    # leg B expires 2026-10-27 (default) and is settled at spot intrinsic: 24300 - 24100 = 200
    sp = spot(NIFTY=[("2026-10-01", 24000.0), ("2026-10-27", 24300.0)])
    out = _run(_roll_up_book(), sp=sp, date_to="2026-10-30")
    ch = out["chains"][0]
    assert ch["last_leg_status"] == "closed_estimated" and ch["estimated"] and ch["last_leg_pnl"] == 100 * (200.0 - 9.0)
    off = _run(_roll_up_book(), sp=sp, date_to="2026-10-30", include_est=False)
    assert off["chains"][0]["last_leg_status"] != "closed_estimated"


def test_chains_cap_and_truncation():
    f = []
    for i in range(3):
        d = f"2026-10-{i + 1:02d}"
        f += [fill("buy", 100, 10.0, d, "09:30", **A), fill("sell", 100, 8.0, d, "10:00", **A), fill("buy", 100, 9.0, d, "10:01", **B),
              fill("sell", 100, 9.0, d, "11:00", **B)]
    out = _run(f, c=cfg(roll_min_chains=1, roll_chains_max=2))
    assert len(out["chains"]) == 2 and out["chains_total"] == 3 and out["chains_truncated"] is True


def test_min_strike_change_filters_small_moves():
    out = _run(_roll_up_book(), c=cfg(roll_min_strike_change_pct=5.0))
    assert out["verdict"]["code"] == "no_rolls"


def test_missing_strike_is_skipped_not_guessed():
    f = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A),
         fill("buy", 100, 9.0, DAY, "10:01", symbol="NIFTYNOSTRIKE", strike=None)]
    assert _run(f)["verdict"]["code"] == "no_rolls"


def test_wording_has_no_advice_words():
    out = _run(_roll_up_book())
    text = (rl.DEFINITION + " ".join(out["extra_assumptions"]) + " ".join(rl.TYPE_LABELS.values())).lower()
    for w in ("should", "recommend", "buy ", "sell ", "advice"):
        assert w not in text


def test_config_defaults_and_validators():
    c = TradeAnalysisSettings()
    assert (c.roll_window_minutes, c.roll_cross_day, c.roll_chain_max_idle_days, c.roll_qty_match_tolerance_pct,
            c.roll_min_strike_change_pct, c.roll_chains_max, c.roll_win_scratch_abs_inr, c.roll_min_chains) == (
        15, False, 5, 0.0, 0.0, 100, 1.0, 3)
    for bad in ({"roll_window_minutes": 0}, {"roll_chains_max": 0}, {"roll_min_chains": 0},
                {"roll_chain_max_idle_days": -1}, {"roll_win_scratch_abs_inr": -1.0}):
        with pytest.raises(ValueError):
            TradeAnalysisSettings(**bad)


# ---- cross-chain double counting regression (each Segment and fill charge counted once) -------------
D2 = "2026-10-02"
RATE = 90.0 / 100000.0


def _overnight_book():
    """Roll on day 1 (A->B), the B leg rolled again on day 2 (B->C), C closed. Hand ledger:
    A -200, B +100, C +500 = +400 gross; six fills, turnover 5600."""
    return _roll_up_book() + [fill("sell", 100, 10.0, D2, "10:00", **B), fill("buy", 100, 7.0, D2, "10:01", **C),
                              fill("sell", 100, 12.0, D2, "11:00", **C)]


def test_overnight_second_roll_counts_each_segment_and_charge_once():
    out = _run(_overnight_book(), periods=_periods(90.0, 100000.0))
    v = out["verdict"]
    assert v["chains"] == 2 and v["rolls"] == 2
    charges = 5600 * RATE
    assert v["gross_pnl"] == pytest.approx(400.0)
    assert v["charges_est"] == pytest.approx(charges, abs=0.01)
    assert v["net_after_costs"] == pytest.approx(400.0 - charges, abs=0.01)
    assert sum(c["net_after_costs"] for c in out["chains"]) == pytest.approx(v["net_after_costs"], abs=0.01)


def test_cross_day_linking_gives_same_total_as_unlinked():
    unlinked = _run(_overnight_book(), periods=_periods(90.0, 100000.0))
    linked = _run(_overnight_book(), periods=_periods(90.0, 100000.0), c=cfg(roll_min_chains=1, roll_cross_day=True))
    assert linked["verdict"]["chains"] == 1
    for k in ("net_after_costs", "gross_pnl", "charges_est"):
        assert linked["verdict"][k] == pytest.approx(unlinked["verdict"][k], abs=0.01)
    assert linked["verdict"]["net_after_costs"] == pytest.approx(400.0 - 5600 * RATE, abs=0.01)


def test_split_roll_counts_shared_leg_once():
    f = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A),
         fill("buy", 100, 9.0, DAY, "10:02", **B),
         fill("sell", 50, 10.0, DAY, "10:20", **B), fill("buy", 50, 7.0, DAY, "10:21", **C),
         fill("sell", 50, 11.0, DAY, "10:30", **B), fill("buy", 50, 8.0, DAY, "10:31", symbol="NIFTYDDD", strike=24300.0),
         fill("sell", 50, 12.0, DAY, "11:30", **C)]
    out = _run(f, periods=_periods(90.0, 100000.0))
    v = out["verdict"]
    assert v["rolls"] == 3 and v["chains"] == 2
    # A -200; B 50*1 + 50*2 = 150; C 50*5 = 250; D open at its own fill price (0)
    turnover = 1000 + 800 + 900 + 500 + 350 + 550 + 400 + 600
    assert v["gross_pnl"] == pytest.approx(200.0)
    assert v["charges_est"] == pytest.approx(turnover * RATE, abs=0.01)
    assert v["net_after_costs"] == pytest.approx(200.0 - turnover * RATE, abs=0.01)


# ==== QA gap-fill (F57): Architect edge cases and reviewer advisories ================================
NAN = float("nan")


def _roll_book(side, itype, new):
    """Open A, close A at 10:00, open ``new`` (a dict of symbol/strike[/expiry]) at 10:01, same side."""
    o, c = ("buy", "sell") if side == "long" else ("sell", "buy")
    return [fill(o, 100, 10.0, DAY, "09:30", itype=itype, **A), fill(c, 100, 9.0, DAY, "10:00", itype=itype, **A),
            fill(o, 100, 9.0, DAY, "10:01", itype=itype, **new)]


@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize("itype", ["CE", "PE"])
@pytest.mark.parametrize("new,kind,dk,dd", [
    (dict(symbol="NIFTYUP", strike=24100.0), "roll_up", 100.0, 0),
    (dict(symbol="NIFTYDN", strike=23900.0), "roll_down", -100.0, 0),
    (dict(symbol="NIFTYOUT", strike=24000.0, expiry="2026-11-24"), "roll_out", 0.0, 28),
    (dict(symbol="NIFTYOUTUP", strike=24100.0, expiry="2026-11-24"), "roll_out_up", 100.0, 28),
    (dict(symbol="NIFTYOUTDN", strike=23900.0, expiry="2026-11-24"), "roll_out_down", -100.0, 28),
])
def test_classification_matrix_strike_direction_is_number_direction(side, itype, new, kind, dk, dd):
    out = _run(_roll_book(side, itype, new))
    ch = out["chains"][0]
    assert ch["roll_types"] == [kind] and ch["side"] == side and ch["itype"] == itype
    assert ch["legs"][1]["strike_change"] == dk and ch["legs"][1]["expiry_days_change"] == dd
    assert {r["key"]: r for r in out["totals"]}[kind]["rolls"] == 1


def test_no_fills_at_all_does_not_raise_and_finds_nothing():
    out = _run([])
    assert out.get("chains", []) == [] and out.get("available") in (True, False)
    if out["available"]:
        assert out["verdict"]["code"] == "no_rolls"


def test_fills_but_no_rolls_gives_no_rolls_with_zero_totals():
    out = _run([fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 12.0, DAY, "10:00", **A)])
    assert out["available"] is True and out["chains"] == [] and out["chains_total"] == 0
    assert out["verdict"]["code"] == "no_rolls" and out["verdict"]["chains"] == 0
    assert all(r["rolls"] == 0 and r["win_rate"] is None for r in out["totals"])


def test_still_open_last_leg_marked_vs_unmarked_flags():
    marked = _run(_roll_up_book())["chains"][0]
    assert marked["still_open"] is True and marked["last_leg_status"] == "open_marked" and marked["estimated"] is True
    assert marked["legs"][-1]["close_date"] is None and marked["legs"][-1]["leg_pnl_kind"] == "open_marked"
    f = _roll_up_book() + [fill("buy", 10, 5.0, "2026-10-20", "10:00", symbol="NIFTYZZZ", strike=25000.0, itype="PE")]
    un = _run(f, date_to="2026-10-25")["chains"][0]
    assert un["still_open"] is True and un["legs"][-1]["leg_pnl_kind"] == "open_unmarked"
    assert un["legs"][-1]["leg_pnl"] is None and un["last_leg_pnl"] is None


def test_missing_strike_is_skipped_and_counted_in_assumptions():
    f = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A),
         fill("buy", 100, 9.0, DAY, "10:01", symbol="NIFTYNOSTRIKE", strike=None)]
    out = _run(f)
    assert out["verdict"]["code"] == "no_rolls"
    assert any("1 fill(s) without a strike" in a for a in out["extra_assumptions"])


def test_nan_strike_is_skipped_not_classified():
    f = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A),
         fill("buy", 100, 9.0, DAY, "10:01", symbol="NIFTYNAN", strike=NAN)]
    out = _run(f)
    assert out["verdict"]["code"] == "no_rolls"


def test_close_without_strike_is_skipped_and_counted():
    f = [fill("buy", 100, 10.0, DAY, "09:30", symbol="NIFTYNS", strike=None),
         fill("sell", 100, 8.0, DAY, "10:00", symbol="NIFTYNS", strike=None),
         fill("buy", 100, 9.0, DAY, "10:01", **B)]
    out = _run(f)
    assert out["verdict"]["code"] == "no_rolls"
    assert any("without a strike" in a and not a.startswith("0 fill") for a in out["extra_assumptions"])


def test_one_close_feeding_partial_opens_tracks_remaining_quantity():
    # close 100 against opens 75 + 75: only 75 + 25 are rolled; the second open keeps 50 as an ordinary open
    f = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A),
         fill("buy", 75, 9.0, DAY, "10:01", **B), fill("buy", 75, 9.0, DAY, "10:02", **C)]
    out = _run(f)
    assert out["verdict"]["rolls"] == 2
    qtys = sorted(c["legs"][1]["qty"] for c in out["chains"])
    assert qtys == [25, 75]
    assert sum(c["realised_closed_legs"] for c in out["chains"]) == -200.0   # 100 units, counted once
    assert out["qty_mismatch_rolls"] == 2


def test_one_open_fed_by_two_partial_closes_is_not_reused():
    f = [fill("buy", 150, 10.0, DAY, "09:30", **A), fill("sell", 75, 8.0, DAY, "10:00", **A),
         fill("sell", 75, 8.0, DAY, "10:01", **A), fill("buy", 150, 9.0, DAY, "10:02", **B)]
    out = _run(f)
    assert out["verdict"]["rolls"] == 2
    assert sum(c["legs"][1]["qty"] for c in out["chains"]) == 150
    assert sum(c["realised_closed_legs"] for c in out["chains"]) == -300.0


def test_expiry_estimate_close_is_never_a_roll_close():
    sp = spot(NIFTY=[("2026-10-01", 24000.0), ("2026-10-27", 24300.0)])
    f = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("buy", 100, 9.0, DAY, "09:35", **B)]
    x = ctx(f, c=cfg(roll_min_chains=1), sp=sp, date_to="2026-10-30")
    assert x.res.est_segments, "fixture must contain expiry-estimate closes"
    out = rl.detect_rolls(x, _periods())
    assert out["verdict"]["code"] == "no_rolls" and out["chains"] == []


def test_multi_underlying_each_pairs_only_within_itself():
    f = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("buy", 100, 10.0, DAY, "09:31", underlying="BANKNIFTY",
                                                                                   symbol="BNFAAA", strike=50000.0),
         fill("sell", 100, 8.0, DAY, "10:00", **A), fill("sell", 100, 8.0, DAY, "10:00", underlying="BANKNIFTY",
                                                          symbol="BNFAAA", strike=50000.0),
         fill("buy", 100, 9.0, DAY, "10:01", underlying="BANKNIFTY", symbol="BNFBBB", strike=50100.0),
         fill("buy", 100, 9.0, DAY, "10:08", **B)]
    out = _run(f)
    by = {c["underlying"]: c for c in out["chains"]}
    assert set(by) == {"NIFTY", "BANKNIFTY"} and out["verdict"]["rolls"] == 2
    assert by["NIFTY"]["legs"][1]["symbol"] == "NIFTYBBB" and by["BANKNIFTY"]["legs"][1]["symbol"] == "BNFBBB"


def test_side_reversal_short_closed_long_opened_is_not_a_roll():
    f = [fill("sell", 100, 10.0, DAY, "09:30", **A), fill("buy", 100, 8.0, DAY, "10:00", **A),
         fill("buy", 100, 9.0, DAY, "10:01", **B)]
    assert _run(f)["verdict"]["code"] == "no_rolls"


@pytest.mark.parametrize("close_hhmm,open_hhmm,expect", [
    ("10:00", "10:15", 1),     # exactly 15 minutes after the close: inside
    ("10:00", "10:16", 0),     # 16 minutes: outside
    ("10:15", "10:00", 1),     # open 15 minutes BEFORE the close: inside
    ("10:16", "10:00", 0),     # open 16 minutes before: outside
])
def test_window_boundary_inclusive_either_order(close_hhmm, open_hhmm, expect):
    f = [fill("buy", 100, 10.0, DAY, "09:00", **A), fill("sell", 100, 8.0, DAY, close_hhmm, **A),
         fill("buy", 100, 9.0, DAY, open_hhmm, **B)]
    if open_hhmm < close_hhmm:       # keep the tradebook chronological: the new leg is bought first
        f = [f[0], f[2], f[1]]
    assert _run(f)["verdict"]["rolls"] == expect


def test_charges_unavailable_headline_inputs_and_net_equals_gross():
    out = _run(_roll_up_book(), periods=[])
    v, ch = out["verdict"], out["chains"][0]
    assert out["charges_available"] is False and out["charges_complete"] is False
    assert v["charges_est"] is None and ch["charges_est"] is None and ch["charges_estimated"] is False
    assert ch["net_after_costs"] == ch["realised_closed_legs"] + (ch["last_leg_pnl"] or 0.0)
    assert v["net_after_costs"] == v["gross_pnl"]


def test_chains_cap_keeps_worst_first_and_totals_unaffected():
    f = []
    for i, px in enumerate((9.0, 7.0, 5.0)):         # chain i loses more as the exit price falls
        d = f"2026-10-{i + 1:02d}"
        f += [fill("buy", 100, 10.0, d, "09:30", **A), fill("sell", 100, 8.0, d, "10:00", **A),
              fill("buy", 100, 9.0, d, "10:01", **B), fill("sell", 100, px, d, "11:00", **B)]
    out = _run(f, periods=_periods(0.0, 1e9), c=cfg(roll_min_chains=1, roll_chains_max=1))
    assert out["chains_truncated"] is True and out["chains_total"] == 3 and len(out["chains"]) == 1
    assert out["chains"][0]["net_after_costs"] == -200.0 + 100 * (5.0 - 9.0)
    assert out["verdict"]["chains"] == 3        # verdict is over all chains, not the capped page


def test_partly_rolled_opening_fill_remainder_closed_by_a_roll_close_charges_each_fill_once():
    """Reviewer advisory #5. buy A 60; sell A 60 (roll R0 into B, but B was bought as 100); sell B 100 (roll R1
    into C 100); sell C 100.  Every fill's charge must be counted exactly once: turnover 4880."""
    f = [fill("buy", 60, 10.0, DAY, "09:30", **A), fill("sell", 60, 8.0, DAY, "10:00", **A),
         fill("buy", 100, 9.0, DAY, "10:02", **B), fill("sell", 100, 10.0, DAY, "10:30", **B),
         fill("buy", 100, 7.0, DAY, "10:31", **C), fill("sell", 100, 12.0, DAY, "11:30", **C)]
    out = _run(f, periods=_periods(90.0, 100000.0))
    turnover = 600 + 480 + 900 + 1000 + 700 + 1200
    assert out["verdict"]["charges_est"] == pytest.approx(turnover * RATE, abs=0.01)


def test_rolled_on_last_leg_overnight_chain_net_and_verdict_unchanged():
    # B bought in chain 1 and rolled out of the next day: chain 1's last leg B is closed only by a roll close
    f = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 100, 8.0, DAY, "10:00", **A),
         fill("buy", 100, 9.0, DAY, "10:02", **B),
         fill("sell", 100, 10.0, "2026-10-02", "10:30", **B), fill("buy", 100, 7.0, "2026-10-02", "10:31", **C),
         fill("sell", 100, 12.0, "2026-10-02", "11:30", **C)]
    out = _run(f, periods=_periods(90.0, 100000.0))
    first = [c for c in out["chains"] if c["legs"][-1]["symbol"] == "NIFTYBBB"][0]
    last = first["legs"][-1]
    assert last["leg_pnl_kind"] == "rolled_on" and last["leg_pnl"] is None and last["close_date"] is None
    assert first["last_leg_status"] == "rolled_on" and first["last_leg_pnl"] is None
    assert first["still_open"] is False and first["estimated"] is False
    for c in out["chains"]:     # chain net = realised closed legs + last leg (null as 0) - charges
        assert c["net_after_costs"] == pytest.approx(
            (c["realised_closed_legs"] or 0.0) + (c["last_leg_pnl"] or 0.0) - (c["charges_est"] or 0.0), abs=0.02)
    assert out["verdict"]["net_after_costs"] == pytest.approx(sum(c["net_after_costs"] for c in out["chains"]), abs=0.02)
    # gross: A-roll closed -200, B-roll closed +100, C closed +500 = 400, counted once each
    assert out["verdict"]["gross_pnl"] == pytest.approx(400.0)


def test_partly_rolled_open_fill_charge_split_between_roll_and_remainder_total_is_exact():
    f = [fill("buy", 100, 10.0, DAY, "09:30", **A), fill("sell", 60, 8.0, DAY, "10:00", **A),
         fill("buy", 60, 9.0, DAY, "10:02", **B), fill("sell", 40, 11.0, DAY, "11:00", **A)]
    out = _run(f, periods=_periods(90.0, 100000.0))
    # A open 1000 + A closes 480 + 440 (40-unit close is a plain trade close, last-leg of nobody) + B open 540:
    # chain holds the 60-unit roll: A open share 600, A close 480, B open 540
    assert out["verdict"]["rolls"] == 1
    assert out["chains"][0]["charges_est"] == pytest.approx((600 + 480 + 540) * RATE, abs=0.01)
