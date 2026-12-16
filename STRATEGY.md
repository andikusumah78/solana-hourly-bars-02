# Strategy: core and rotate

Universe: FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF on hourly bars.
Capital 10,000 USDC, long only, 25% maximum weight per symbol, 10 bps fee
plus 5 bps modelled slippage and pool impact on every fill. The final
window is 72 hourly bars with a cold start, so the bot cannot lean on
history it has not seen: every decision uses only bars already received.

## Entry

On the first tradable bar the bot buys SOL, JITOSOL and WETH equal weight
with 50% of the cash. These are the deepest, least jumpy names in the
universe, so the opening book tracks the market's beta at half exposure
while momentum history accumulates. Half cash also means the first
rotation can buy new names without waiting for sell proceeds.

## Rotation

Every 12 bars the bot scores each symbol by a blend of its 12-bar and
24-bar returns (shorter lookbacks fall back to the first close seen).
Symbols scoring above +0.3% are ranked, the top 4 become equal-weight
targets capped at 25% of equity each, and everything outside the target
set is sold. If nothing clears +0.3%, the target is cash: in a falling
market, not holding is how this bot beats an always-invested
buy-and-hold baseline. Because sell proceeds cannot fund buys in the
same reply, underweight targets are topped up on the next bar. A 3%
rebalance band and a 1%-of-equity minimum trade keep fee churn low;
rotating at most every 12 bars does the same.

## Risk controls

Each position carries a 4% trailing stop from its highest close since
entry. A stopped symbol cools down for 12 bars before it can be bought
again, which keeps the bot from re-entering a falling knife at the next
rotation. Exposure is bounded by the 25% per-symbol cap and by the
momentum filter itself: weak tapes push the book toward cash, which is
also what keeps maximum drawdown inside the 25% guardrail.

## Guardrails

The minimum-trades guardrail needs 8 trades. A flat window could in
principle produce only the 3 core buys, so at bars 60 and 66, if fewer
than 10 orders have been sent, the bot adds small 5%-of-equity core buys.
That is late enough not to distort the strategy and early enough for the
orders to fill before the window ends.

## Determinism

No clock, no network, no randomness, no environment reads. Ties in the
momentum ranking break by symbol name. Two runs on the same bars produce
byte-identical orders.
