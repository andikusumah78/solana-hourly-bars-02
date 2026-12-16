"""Core-and-rotate bot for the agent-fun/bars-replay/v1 hourly bar replay.

The hello message names the universe and the caps; each batch carries one
hourly bar per symbol plus the account, and this bot answers with orders
decided on that bar, which fill at the next bar's open.

Strategy, deterministic and offline, pure standard library:

- First tradable bar: buy a defensive core (SOL, JITOSOL, WETH) equal
  weight with half the cash, so the book is never fully exposed before
  any momentum history exists.
- Every 12 bars: rotate toward the top 4 symbols whose blended 12-bar
  and 24-bar momentum clears +0.3%. Targets are equal weight, capped at
  25% of equity per symbol; when nothing clears the bar the target is
  cash. Sell proceeds cannot fund buys in the same reply, so underweight
  targets are topped up on the following bar.
- A 4% trailing stop from each position's highest close since entry
  sells the position and cools that symbol down for 12 bars.
- A late guardrail pass makes sure at least 8 trades happen even in a
  flat window where rotations never trigger.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

CORE = ("SOL", "JITOSOL", "WETH")
CORE_FRACTION = 0.50
ROTATE_EVERY = 12
TOP_N = 4
MOMENTUM_MIN = 0.003
MAX_WEIGHT = 0.25
TRAIL_STOP = 0.04
COOLDOWN_BARS = 12
MAX_SLIPPAGE_BPS = 400
MIN_TRADE_FRACTION = 0.01
REBALANCE_BAND = 0.03

closes = {}
peaks = {}
cooldown_until = {}
pending_targets = {}
orders_sent = 0
started = False


def record_bars(batch):
    for bar in batch["bars"]:
        symbol = bar["symbol"]
        close = int(bar["c"])
        closes.setdefault(symbol, []).append(close)


def momentum(symbol):
    history = closes.get(symbol) or []
    if len(history) < 2:
        return None
    last = history[-1]
    back12 = history[-13] if len(history) > 12 else history[0]
    back24 = history[-25] if len(history) > 24 else history[0]
    if back12 <= 0 or back24 <= 0:
        return None
    return 0.5 * (last / back12 - 1.0) + 0.5 * (last / back24 - 1.0)


def position_value(state, symbol):
    holding = state.positions.get(symbol)
    if holding is None or holding.qty <= 0:
        return 0
    return state.value(symbol, holding.qty)


def buy_order(state, symbol, spend, budget):
    """A buy order for spend quote units, clipped to cash, cap and budget."""
    if spend <= 0 or budget <= 0:
        return None
    spend = min(spend, budget, state.cash, state.weight_room(symbol))
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    if spend < max(min_notional, int(state.equity * MIN_TRADE_FRACTION)):
        return None
    return {
        "side": "buy",
        "symbol": symbol,
        "notional_quote_units": spend,
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def sell_order(state, symbol, fraction):
    holding = state.positions.get(symbol)
    if holding is None or holding.qty <= 0 or fraction <= 0:
        return None
    qty = holding.qty if fraction >= 0.999 else int(holding.qty * fraction)
    if qty <= 0:
        return None
    return {
        "side": "sell",
        "symbol": symbol,
        "qty": qty,
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def trailing_stops(state):
    orders = []
    for symbol in sorted(state.positions):
        history = closes.get(symbol) or []
        if not history:
            continue
        last = history[-1]
        peak = max(peaks.get(symbol, last), last)
        peaks[symbol] = peak
        if peak > 0 and last <= peak * (1.0 - TRAIL_STOP):
            order = sell_order(state, symbol, 1.0)
            if order is not None:
                orders.append(order)
                cooldown_until[symbol] = state.seq + COOLDOWN_BARS
                peaks.pop(symbol, None)
                pending_targets.pop(symbol, None)
    return orders


def rotation_targets(state):
    scored = []
    for symbol in sorted(closes):
        if state.seq < cooldown_until.get(symbol, -1):
            continue
        score = momentum(symbol)
        if score is not None and score > MOMENTUM_MIN:
            scored.append((score, symbol))
    scored.sort(key=lambda item: (-item[0], item[1]))
    picked = [symbol for _, symbol in scored[:TOP_N]]
    if not picked:
        return {}
    weight = min(MAX_WEIGHT, 1.0 / len(picked))
    return {symbol: weight for symbol in picked}


def rebalance(state, targets, allow_buys):
    """Sell what is outside or above target; buy underweight with cash."""
    orders = []
    equity = state.equity
    for symbol in sorted(state.positions):
        value = position_value(state, symbol)
        if value <= 0:
            continue
        target_value = int(equity * targets.get(symbol, 0.0))
        excess = value - target_value
        if targets.get(symbol, 0.0) == 0.0:
            order = sell_order(state, symbol, 1.0)
            if order is not None:
                orders.append(order)
                peaks.pop(symbol, None)
        elif excess > equity * REBALANCE_BAND:
            order = sell_order(state, symbol, excess / value)
            if order is not None:
                orders.append(order)
    if allow_buys:
        budget = state.cash
        for symbol in sorted(targets):
            if state.seq < cooldown_until.get(symbol, -1):
                continue
            want = int(equity * targets[symbol]) - position_value(state, symbol)
            if want <= equity * REBALANCE_BAND:
                continue
            order = buy_order(state, symbol, want, budget)
            if order is not None:
                orders.append(order)
                budget -= order["notional_quote_units"]
    return orders


def core_entry(state):
    orders = []
    budget = int(state.cash * CORE_FRACTION)
    each = budget // len(CORE)
    for symbol in CORE:
        if symbol not in closes:
            continue
        order = buy_order(state, symbol, each, budget)
        if order is not None:
            orders.append(order)
            budget -= order["notional_quote_units"]
    return orders


def guardrail_topup(state):
    """Late small core buys so a flat window still clears 8 trades."""
    orders = []
    budget = state.cash
    each = int(state.equity * 0.05)
    for symbol in CORE:
        if symbol not in closes:
            continue
        if state.seq < cooldown_until.get(symbol, -1):
            continue
        order = buy_order(state, symbol, each, budget)
        if order is not None:
            orders.append(order)
            budget -= order["notional_quote_units"]
    return orders


def on_batch(state, batch):
    global orders_sent, pending_targets, started
    record_bars(batch)
    if state.warming_up:
        return []
    seq = state.seq - state.warmup_bars
    orders = []
    if not started:
        started = True
        orders = core_entry(state)
    else:
        orders = trailing_stops(state)
        stopped = {order["symbol"] for order in orders}
        if seq > 0 and seq % ROTATE_EVERY == 0:
            pending_targets = rotation_targets(state)
            for symbol in stopped:
                pending_targets.pop(symbol, None)
            orders += rebalance(state, pending_targets, allow_buys=True)
        elif pending_targets and seq % ROTATE_EVERY == 1:
            orders += rebalance(state, pending_targets, allow_buys=True)
            pending_targets = {}
        if seq in (60, 66) and orders_sent + len(orders) < 10:
            orders += guardrail_topup(state)
    cap = state.hello["caps"]["max_orders_per_bar"]
    orders = orders[:cap]
    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
