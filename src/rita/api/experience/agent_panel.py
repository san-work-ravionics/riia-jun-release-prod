from __future__ import annotations

from pathlib import Path
from typing import List, TypedDict

import base64
import io
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import structlog
from fastapi import APIRouter, HTTPException
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1/agent-panel", tags=["agent-panel"])

# ── Data ─────────────────────────────────────────────────────────────────────
_DATA_PATH = Path(__file__).parent.parent.parent.parent.parent / "data" / "raw" / "ASML" / "asml_2001-2026.csv"

def _load_april_data() -> pd.DataFrame:
    df = pd.read_csv(_DATA_PATH, parse_dates=["date"])
    df.columns = [c.lower() for c in df.columns]
    apr = df[(df["date"].dt.year == 2026) & (df["date"].dt.month == 4)].reset_index(drop=True)
    return apr

_asml = _load_april_data()

STARTING_CAPITAL = 10_000.0
VOLATILITY_LIMIT = 0.05       # day's (high - low) / open above this blocks BUY and SELL
LIQUIDITY_FLOOR_EUR = 100.0   # a BUY may not leave less cash than this

VOLATILITY_BLOCK_REASON = "Volatility Shield: intraday range above 5%."
LIQUIDITY_BLOCK_REASON = "Liquidity Floor: this BUY would leave less than €100 in cash."

# ── Session state ─────────────────────────────────────────────────────────────
SESSION_DATA: dict[str, dict] = {}

# ── AgentState ────────────────────────────────────────────────────────────────
class AgentState(TypedDict):
    date: str
    price_data: dict
    regime: str
    policy: str
    probability: float
    proposal: dict
    compliance_status: str
    blocked: bool
    block_reason: str
    logs: List[str]
    hitl_status: str
    cash: float
    holdings: float
    portfolio_value: float
    portfolio_history: List[float]
    cash_history: List[float]
    collaboration_insight: str


# ── Agent nodes ───────────────────────────────────────────────────────────────

def context_agent(state: AgentState) -> AgentState:
    price = state["price_data"]["close"]
    prior = _asml[_asml["date"] < pd.to_datetime(state["date"])]["close"]
    prev_price = prior.iloc[-1] if not prior.empty else price
    change = (price - prev_price) / prev_price
    if abs(change) > 0.03:
        regime = "High Volatility"
    elif change > 0.01:
        regime = "Bull Trending"
    elif change < -0.01:
        regime = "Bear Trending"
    else:
        regime = "Quiet Mean-Reverting"
    state["regime"] = regime
    state["logs"].append(f"Context Agent: Identified regime as {regime} based on {change:.2%} change.")
    return state


def strategy_agent(state: AgentState) -> AgentState:
    regime = state["regime"]
    if regime == "High Volatility":
        policy = "Wide Stops (5%), Targets (1%) - Protective Mode"
    elif regime == "Bull Trending":
        policy = "Tight Stops (1%), Targets (5%) - Trend Following"
    else:
        policy = "Standard 2%/2% - Scalping Mode"
    state["policy"] = policy
    state["logs"].append(f"Strategy Agent: Dynamic Policy set to {policy}.")
    return state


def probability_agent(state: AgentState) -> AgentState:
    regime = state["regime"]
    base_prob = 0.65
    if regime == "High Volatility":
        base_prob = 0.35
    elif regime == "Bull Trending":
        base_prob = 0.82
    state["probability"] = base_prob
    state["logs"].append(f"Probability Agent: Success probability is fixed at {base_prob:.0%} for this regime (not measured from history).")
    return state


def portfolio_manager_agent(state: AgentState) -> AgentState:
    """Proposes a trade only — does not execute. Execution happens in the endpoint after HITL."""
    prob = state["probability"]
    price = state["price_data"]["close"]
    cash = state["cash"]
    holdings = state["holdings"]

    if prob > 0.70 and cash >= price:
        shares = int(cash * 0.2 / price)
        if shares > 0:
            state["proposal"] = {"action": "BUY", "shares": shares, "size": "20%"}
            state["logs"].append(
                f"Portfolio Manager: Proposed BUY {shares} share{'s' if shares != 1 else ''} "
                f"at €{price:.2f} (20% of cash)."
            )
        else:
            state["proposal"] = {"action": "WAIT", "shares": 0, "size": "0%"}
            state["logs"].append("Portfolio Manager: Cash too low for a full share. WAIT.")
    elif prob < 0.40 and holdings >= 1:
        shares = max(1, int(holdings * 0.2))
        shares = min(shares, int(holdings))
        state["proposal"] = {"action": "SELL", "shares": shares, "size": "20%"}
        state["logs"].append(
            f"Portfolio Manager: Proposed SELL {shares} share{'s' if shares != 1 else ''} "
            f"at €{price:.2f} (defensive reduction)."
        )
    else:
        state["proposal"] = {"action": "WAIT", "shares": 0, "size": "0%"}
        state["logs"].append("Portfolio Manager: No edge detected. WAIT.")

    # Portfolio value uses pre-trade state; endpoint will override after execution.
    state["portfolio_value"] = cash + (holdings * price)
    return state


def _breaches_liquidity_floor(cash: float, shares: int, price: float) -> bool:
    return cash - shares * price < LIQUIDITY_FLOOR_EUR


def compliance_gate(state: AgentState) -> AgentState:
    """Applies the trade-blocking rules. A day is blocked only if a BUY or SELL was proposed."""
    pd_ = state["price_data"]
    action = state["proposal"].get("action", "WAIT")
    flags: list[str] = []
    reasons: list[str] = []

    if (pd_["high"] - pd_["low"]) / pd_["open"] > VOLATILITY_LIMIT:
        flags.append("FLAGGED: Extreme Intraday Volatility")
        if action in ("BUY", "SELL"):
            reasons.append(VOLATILITY_BLOCK_REASON)

    if action == "BUY" and _breaches_liquidity_floor(
        state["cash"], state["proposal"].get("shares", 0), pd_["close"]
    ):
        flags.append("FLAGGED: Liquidity Floor")
        reasons.append(LIQUIDITY_BLOCK_REASON)

    state["compliance_status"] = "; ".join(flags) if flags else "PASSED"
    state["blocked"] = bool(reasons)
    state["block_reason"] = " ".join(reasons)
    suffix = f" {action} blocked." if state["blocked"] else ""
    state["logs"].append(f"Compliance Agent: Status - {state['compliance_status']}.{suffix}")
    return state


def _build_narrator_insight(state: AgentState) -> str:
    regime = state["regime"]
    prob = state["probability"]
    action = state["proposal"].get("action", "WAIT")
    price = state["price_data"]["close"]

    regime_sentences = {
        "High Volatility": (
            f"Elevated price swings flagged a High Volatility regime — "
            f"with success probability fixed at only {prob:.0%} for it, the stance tilted firmly defensive."
        ),
        "Bull Trending": (
            f"A clear upward push confirmed a Bull Trending regime, "
            f"where success probability is fixed at {prob:.0%} — agents aligned on a trend-following stance."
        ),
        "Bear Trending": (
            f"Sustained selling pressure placed the market in Bear Trending territory; "
            f"with success probability fixed at {prob:.0%}, taking on new exposure looked unattractive."
        ),
        "Quiet Mean-Reverting": (
            f"A low-volatility, directionless session signalled a Quiet Mean-Reverting regime — "
            f"agents adopted a measured scalping posture, with success probability fixed at {prob:.0%}."
        ),
    }
    s1 = regime_sentences.get(
        regime, f"Agents detected a {regime} regime, with success probability fixed at {prob:.0%}."
    )

    if state["blocked"]:
        s2 = f"The Compliance Gate blocked the proposed {action}. {state['block_reason']}"
    elif action == "BUY":
        shares = state["proposal"].get("shares", 0)
        s2 = (
            f"The Portfolio Manager proposed buying {shares} share{'s' if shares != 1 else ''} "
            f"at €{price:.2f} — awaiting human approval before committing capital."
        )
    elif action == "SELL":
        shares = state["proposal"].get("shares", 0)
        s2 = (
            f"The Portfolio Manager proposed selling {shares} share{'s' if shares != 1 else ''} "
            f"at €{price:.2f} — awaiting human approval."
        )
    else:
        s2 = f"The Portfolio Manager held position at €{price:.2f}. No trade was proposed."
    return f"{s1} {s2}"


def narrator_agent(state: AgentState) -> AgentState:
    state["collaboration_insight"] = _build_narrator_insight(state)
    state["logs"].append("SYSTEM: Narrator insight generated.")
    return state


# ── LangGraph workflow ────────────────────────────────────────────────────────
_workflow = StateGraph(AgentState)
_workflow.add_node("context", context_agent)
_workflow.add_node("strategy", strategy_agent)
_workflow.add_node("probability", probability_agent)
_workflow.add_node("portfolio_manager", portfolio_manager_agent)
_workflow.add_node("compliance", compliance_gate)
_workflow.add_node("narrator", narrator_agent)
_workflow.set_entry_point("context")
_workflow.add_edge("context", "strategy")
_workflow.add_edge("strategy", "probability")
_workflow.add_edge("probability", "portfolio_manager")
_workflow.add_edge("portfolio_manager", "compliance")
_workflow.add_edge("compliance", "narrator")
_workflow.add_edge("narrator", END)

_memory = MemorySaver()
_graph = _workflow.compile(checkpointer=_memory)


# ── Request models ────────────────────────────────────────────────────────────
class StepRequest(BaseModel):
    day_index: int
    thread_id: str


class ThreadRequest(BaseModel):
    thread_id: str


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/run-day")
async def run_day(req: StepRequest) -> dict:
    if req.day_index == -1:
        return {"status": "PONG"}

    if req.day_index >= len(_asml):
        raise HTTPException(status_code=400, detail="End of data reached")

    row = _asml.iloc[req.day_index]

    if req.thread_id not in SESSION_DATA or req.day_index == 0:
        SESSION_DATA[req.thread_id] = {
            "cash": STARTING_CAPITAL,
            "holdings": 0.0,
            "portfolio_value": STARTING_CAPITAL,
            "buy_history": [],
            "sell_history": [],
            "pending": None,
            "blocked_reason": "",
        }

    sess = SESSION_DATA[req.thread_id]

    initial_state: AgentState = {
        "date": row["date"].strftime("%Y-%m-%d"),
        "price_data": {
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": int(row["volume"]),
        },
        "regime": "",
        "policy": "",
        "probability": 0.0,
        "proposal": {},
        "compliance_status": "",
        "blocked": False,
        "block_reason": "",
        "logs": [],
        "hitl_status": "pending",
        "cash": sess["cash"],
        "holdings": sess["holdings"],
        "portfolio_value": sess["portfolio_value"],
        "portfolio_history": [],
        "cash_history": [],
        "collaboration_insight": "",
    }

    config = {"configurable": {"thread_id": req.thread_id}}
    final_state = _graph.invoke(initial_state, config)

    action = final_state["proposal"].get("action", "WAIT")
    price = final_state["price_data"]["close"]

    awaiting_approval = action in ("BUY", "SELL") and not final_state["blocked"]
    sess["blocked_reason"] = final_state["block_reason"]

    if awaiting_approval:
        # Both BUY and SELL are deferred — execution requires human approval via /confirm-day.
        # A blocked proposal is never stored, so it cannot be executed.
        sess["pending"] = {
            "action": action,
            "date": final_state["date"],
            "price": price,
            "shares": final_state["proposal"].get("shares", 0),
        }
    else:
        sess["pending"] = None

    sess["portfolio_value"] = sess["cash"] + sess["holdings"] * price

    log.info(
        "agent_panel.day_complete",
        date=final_state["date"],
        regime=final_state["regime"],
        action=action,
        blocked=final_state["blocked"],
        portfolio=round(sess["portfolio_value"], 2),
    )

    response = dict(final_state)
    response["cash"] = sess["cash"]
    response["holdings"] = sess["holdings"]
    response["portfolio_value"] = sess["portfolio_value"]
    response["pending"] = awaiting_approval
    response["buy_history"] = sess["buy_history"]
    response["sell_history"] = sess["sell_history"]
    return response


@router.post("/confirm-day")
async def confirm_day(req: ThreadRequest) -> dict:
    """Applies a pending BUY or SELL proposal after human approval."""
    sess = SESSION_DATA.get(req.thread_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    if sess.get("blocked_reason"):
        raise HTTPException(status_code=409, detail=f"Trade blocked. {sess['blocked_reason']}")
    pending = sess.get("pending")
    if not pending:
        raise HTTPException(status_code=400, detail="No pending proposal to confirm")

    action = pending.get("action", "BUY")
    shares = pending["shares"]
    price = pending["price"]

    if action == "BUY":
        investment = shares * price
        if investment > sess["cash"]:
            raise HTTPException(status_code=400, detail="Insufficient cash for this purchase")
        if _breaches_liquidity_floor(sess["cash"], shares, price):
            sess["pending"] = None
            sess["blocked_reason"] = LIQUIDITY_BLOCK_REASON
            raise HTTPException(status_code=409, detail=f"Trade blocked. {LIQUIDITY_BLOCK_REASON}")
        sess["cash"] -= investment
        sess["holdings"] += shares
        sess["buy_history"].append({"date": pending["date"], "price": price, "shares": shares})
    else:  # SELL
        actual_shares = min(shares, int(sess["holdings"]))
        if actual_shares <= 0:
            raise HTTPException(status_code=400, detail="No holdings to sell")
        sess["cash"] += actual_shares * price
        sess["holdings"] -= actual_shares
        shares = actual_shares
        sess["sell_history"].append({"date": pending["date"], "price": price, "shares": shares})

    sess["portfolio_value"] = sess["cash"] + sess["holdings"] * price
    sess["pending"] = None

    return {
        "status": "confirmed",
        "action": action,
        "cash": sess["cash"],
        "holdings": sess["holdings"],
        "portfolio_value": sess["portfolio_value"],
        "shares_traded": shares,
        "price": price,
        "buy_history": sess["buy_history"],
        "sell_history": sess["sell_history"],
    }


@router.post("/reject-day")
async def reject_day(req: ThreadRequest) -> dict:
    """Clears a pending BUY or SELL proposal without executing it."""
    sess = SESSION_DATA.get(req.thread_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    sess["pending"] = None
    return {
        "status": "rejected",
        "cash": sess["cash"],
        "holdings": sess["holdings"],
        "portfolio_value": sess["portfolio_value"],
    }


@router.get("/plot/{day_index}")
async def get_plot(day_index: int) -> dict:
    data_slice = _asml.iloc[: day_index + 1]
    fig, ax = plt.subplots(figsize=(6, 3))
    ax.plot(data_slice["date"], data_slice["close"], marker="o", color="#0284c7", linewidth=1.5)
    ax.set_title(f"ASML — Day {day_index + 1}", fontsize=10, color="#1e293b")
    ax.grid(alpha=0.2)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", transparent=True)
    plt.close(fig)
    return {"image": base64.b64encode(buf.getvalue()).decode()}
