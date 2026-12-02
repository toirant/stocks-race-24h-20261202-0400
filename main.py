"""Momentum-weighted rotation bot for the stocks-race-24h-20261202-0400 bounty.

Idea: the four xStocks are one correlated basket, and the only durable edge in a
24-hour replay is slow cross-sectional momentum. Once an hour the bot looks at
each asset's trailing 240-minute return, invests only while the basket as a
whole is still trending up (mean 240-minute return above 0.1%), and splits its
money across the assets in proportion to their positive trailing returns,
capped at 35% of equity per name. When the basket trend fades it sells back to
cash instead of holding through the chop. Rebalancing toward moving targets,
with a $10 dead band, produces the steady trickle of small trades the
guardrails ask for without paying a round trip on every minute of noise.

Costs discipline: a full round trip costs about 40 bps (10 bps fee, 5 bps
slippage, a few bps of pool impact each way), so the bot never chases a move
smaller than the trend it is riding. It holds at most four names, never
shorts, never uses leverage, and its orders are pure functions of the bars it
has been sent, so two runs on the same data answer byte for byte alike.

Protocol: agent-fun/bars-replay/v1, spoken through the kit's Python shim in
vendor/ (a byte-for-byte copy of the kit SDK, which the authorship rules leave
out of the counts). The bot reads one JSON line per minute (hello, then a batch
per bar, then done) and answers every batch with exactly one reply.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# The four xStocks in the universe, in a fixed order so iteration is stable.
SYMBOLS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]

# --- strategy constants, tuned on the published dev window -------------------
LOOKBACK_BARS = 240      # trailing window for the momentum score, in minutes
REBALANCE_EVERY = 60     # rebalance once an hour, on seqs divisible by 60
INVEST_FRACTION = 0.90   # share of equity deployed while the trend is on
MAX_WEIGHT = 0.35        # cap per name, as a share of equity (harness cap: 0.50)
BASKET_FLOOR = 0.001     # mean 240-minute basket return needed to stay invested
DEAD_BAND_USD = 10.0     # ignore a weight drift smaller than this, in USDC
MIN_ORDER_USD = 10.0     # smallest buy; sells may empty a position instead
MAX_SLIPPAGE_BPS = 200   # generous guard against an open gapping from the close
WINDOW_BARS = 1440       # bars in the window; the last batch takes no orders


class TrendBook:
    """Per-symbol close history and the hourly momentum rebalance."""

    def __init__(self):
        # closes[symbol] is the list of that symbol's closes, oldest first.
        self.closes = {s: [] for s in SYMBOLS}
        # last bar time seen per symbol, so a missing bar never double-counts.
        self.last_t = {s: None for s in SYMBOLS}
        # The harness's own scales, filled in from hello before the first batch.
        self.symbol_info = {}
        self.quote_scale = 6

    def note_hello(self, state):
        self.quote_scale = state.hello["capital"]["quote_scale"]
        for symbol, info in state.symbols.items():
            self.symbol_info[symbol] = info

    def note_batch(self, state, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol not in self.closes:
                continue
            if self.last_t[symbol] == bar["t"]:
                continue
            self.last_t[symbol] = bar["t"]
            self.closes[symbol].append(int(bar["c"]))

    def trailing_return(self, symbol):
        """Trailing LOOKBACK_BARS-minute return, or None without the history."""
        hist = self.closes[symbol]
        if len(hist) <= LOOKBACK_BARS:
            return None
        return hist[-1] / hist[-LOOKBACK_BARS - 1] - 1.0

    def decide(self, state):
        """Orders for this batch, or [] when nothing is due."""
        if state.warming_up:
            return []
        if state.seq >= state.warmup_bars + WINDOW_BARS - 1:
            return []  # orders on the last batch are rejected; skip them
        if state.seq % REBALANCE_EVERY != 0:
            return []
        returns = {}
        for symbol in SYMBOLS:
            r = self.trailing_return(symbol)
            if r is None:
                return []  # history still building; wait for the full window
            returns[symbol] = r
        basket = sum(returns.values()) / len(SYMBOLS)
        targets = {s: 0.0 for s in SYMBOLS}
        if basket > BASKET_FLOOR:
            scores = {s: max(0.0, returns[s]) for s in SYMBOLS}
            total = sum(scores.values())
            if total > 0.0:
                for symbol in SYMBOLS:
                    targets[symbol] = min(
                        INVEST_FRACTION * scores[symbol] / total, MAX_WEIGHT
                    )
                weight_sum = sum(targets.values())
                if weight_sum > INVEST_FRACTION:
                    scale = INVEST_FRACTION / weight_sum
                    for symbol in SYMBOLS:
                        targets[symbol] *= scale
        equity = state.equity / 1_000_000.0  # quote units are micro-USDC
        orders = []
        # Sells first: their proceeds never fund a buy in the same reply.
        for symbol in SYMBOLS:
            close = state.close(symbol)
            if close is None:
                continue
            held = state.positions.get(symbol)
            held_value = state.value(symbol, held.qty) / 1_000_000.0 if held else 0.0
            target_value = targets[symbol] * equity
            if held_value - target_value > DEAD_BAND_USD:
                qty = self._qty_for_value(symbol, close, held_value - target_value)
                qty = min(qty, held.qty)
                if qty > 0:
                    orders.append(
                        {
                            "side": "sell",
                            "symbol": symbol,
                            "qty": qty,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        }
                    )
        # Buys next, sized from the cash on hand at decision time.
        cash = state.cash / 1_000_000.0
        for symbol in SYMBOLS:
            close = state.close(symbol)
            if close is None:
                continue
            held = state.positions.get(symbol)
            held_value = state.value(symbol, held.qty) / 1_000_000.0 if held else 0.0
            target_value = targets[symbol] * equity
            if target_value - held_value > DEAD_BAND_USD:
                room = MAX_WEIGHT * equity - held_value
                spend = min(target_value - held_value, cash, room)
                if spend >= MIN_ORDER_USD:
                    orders.append(
                        {
                            "side": "buy",
                            "symbol": symbol,
                            "notional_quote_units": int(spend * 1_000_000),
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        }
                    )
                    cash -= spend
        return orders

    def _qty_for_value(self, symbol, price, value_usd):
        """Raw token units worth value_usd at price (price is in price-scale units).

        The shim values a holding as qty * price * 10**quote_scale //
        10**(qty_scale + price_scale); inverting with the hello's own scales
        keeps this exact for whatever the harness sends.
        """
        info = self.symbol_info[symbol]
        qty_scale = info["qty_scale"]
        price_scale = info["price_scale"]
        qty = (
            int(value_usd * 1_000_000)
            * 10 ** (qty_scale + price_scale)
            // (price * 10**self.quote_scale)
        )
        return qty


BOOK = TrendBook()


def on_hello(state):
    BOOK.note_hello(state)


def on_batch(state, batch):
    BOOK.note_batch(state, batch)
    return BOOK.decide(state)


makefun_bars.run(on_batch, on_hello=on_hello)
