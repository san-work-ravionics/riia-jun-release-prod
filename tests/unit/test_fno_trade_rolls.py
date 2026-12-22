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
