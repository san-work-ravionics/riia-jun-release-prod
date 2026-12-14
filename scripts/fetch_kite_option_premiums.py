"""Fetch the Zerodha put + call option ladder for India F&O names and write the snapshot CSV.

Run LOCALLY with the RITA server's Kite session valid (Manoeuvre -> Zerodha login):

    ~/work/py-shared-env/dev/bin/python scripts/fetch_kite_option_premiums.py [NIFTY BANKNIFTY ...]

Writes data/input/kite/put_premiums.csv (PE and CE rows). Deploy rsyncs data/input/ to EC2, where
/portfolio-hedge and /hedge-reasoning read it when no live Kite is reachable (snapshots older than
10 days, or past expiry, are ignored -> Black-Scholes estimate).
Default instruments: every F&O-eligible India name plus NIFTY and BANKNIFTY.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rita.api.experience.portfolio_hedge import _FNO_ELIGIBLE  # noqa: E402
from rita.services.kite_market_data import (  # noqa: E402
    PUT_CSV_RELPATH,
    fetch_option_chain,
    write_option_csv,
)


def main(argv: list[str]) -> int:
    instruments = [a.upper() for a in argv] or sorted(_FNO_ELIGIBLE) + ["NIFTY", "BANKNIFTY"]
    rows, failed = [], []
    for inst in instruments:
        chain = fetch_option_chain(inst)
        if chain:
            rows.extend(chain)
            pe = sum(1 for r in chain if r["tradingsymbol"].endswith("PE"))
            print(f"  {inst:<11} {pe} PE + {len(chain) - pe} CE, expiry {chain[0]['expiry']}, spot {chain[0]['spot']:g}")
        else:
            failed.append(inst)
            print(f"  {inst:<11} no data")
    if not rows:
        print("No data fetched — is the Kite session valid? CSV not written.")
        return 1
    out = ROOT / "data" / "input" / PUT_CSV_RELPATH
    write_option_csv(out, rows)
    print(f"Wrote {len(rows)} rows for {len(instruments) - len(failed)} instruments -> {out.relative_to(ROOT)}")
    if failed:
        print("No data for: " + ", ".join(failed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
