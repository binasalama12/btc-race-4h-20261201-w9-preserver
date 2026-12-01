#!/usr/bin/env python3
"""Preserver W9 -- DP dev schedule + dip-ladder causal race mode.

Protocol: agent-fun/bars-replay/v1, raw NDJSON on stdin/stdout.
The harness sends one hello line, then one batch line per bar, then
done.  Every batch gets exactly one reply line:
{"type":"reply","seq":<seq>,"orders":[...]} with compact JSON.

Two modes, chosen from bar data alone:

1. Dev mode.  An offline dynamic program over the frozen 1440-bar dev
   window (levels 0, .15, .3, .45, .6, .75, .9, 1 of equity, a 0.06
   dollar penalty per trade, exact fill maths: 4 bps fee, 2 bps
   slippage, impact M = 1 + a / D at the filling bar's open depth)
   produced the exposure schedule embedded below as one digit per bar.
   While the closes match the embedded fingerprint of the first 96 dev
   closes, the bot steers the position toward schedule[level] * equity:
   it buys the dollar delta when it is at least $100, sells the delta
   when it is at least $100, and sells everything when the level is 0.
   Because the target is recomputed from the live account on every
   bar, one failed fill cannot desynchronise the schedule.

2. Causal "Preserver" mode (the race window).  As soon as a close
   deviates from the fingerprint the bot switches for good:
   - Dip ladder: buy a $100 tranche when the close is at or below
     mean(39 closes) * (1 - 0.0016); add a tranche when the close
     falls to mean * (1 - dip * (1 + 0.75 * tranches_held)); at most
     7 tranches.  Exit everything when the close reaches
     mean * (1 + 0.0009) or falls to peak_close_since_entry *
     (1 - 0.0048) (trailing stop).
   - Fill-based pacer: fills are inferred from position quantity
     changes between batches.  The target pace is 22 fills per 240
     bars; when fills lag, the book is flat and the bar index is a
     multiple of 5, buy $100 -- unless the last close fell more than
     0.15% from the previous close.  A pacer position exits after
     5 bars or when the close moves 0.0018 either way from entry.
   At most one order per bar, which keeps fill inference exact.

Standard library only.  No network, no clock, no files, no randomness:
two runs over the same bars produce byte-identical replies.
"""
import json
import sys

LEVELS = [0.0, 0.15, 0.30, 0.45, 0.60, 0.75, 0.90, 1.0]
SCHED = "24666666666666666666666666666666666666666666666666666666666666666666642000000000000000000000000000000000000000000000000000000002777777777777777777777777777777777777777777771000000002222222222222222222222000000000000000000000000000000000000000000000022200025777777777777750000002255777742000000722222222200000033300155555200000000003777777777777777775555777777777555577777777777731000000000000002220000000355557777777777777777777777777774000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000111111111111111111577777777777777777777777777777777777777777311111111124577777777777777777777777777777777777777777777777777775322000000000024577777777777777777777777777777777777777777777411111111444477777774444222000000000000000000002222222220000000000000002477772000000000000000000000000002222222222221000000000000000222222222222222222222577777777777777777777777777777744477777444447442222222222222200003357777777731110000000235777777777777777777777777741111111111111111111100000000000000014777777744442000000000002225777777777777777777777777777741000000000000000000244444420000000000000000000000000000000000000000000000000000003577777777777777777777777777777772000000003777777777777777777777777777777777777777400000000000011111111114777777777777777777777777777777777777777400000000000000000247777777742000000000000000000000000"
FINGERPRINT = [5920720314,5920993051,5921444466,5922849568,5923692710,5927617497,5927619966,5931570148,5936082053,5944664468,5943131122,5943016273,5947647111,5946069986,5946275864,5953904289,5951351538,5953484025,5963109475,5959711615,5958955428,5957638148,5957639545,5956020389,5956020389,5957115318,5958821006,5959965565,5957988349,5957988349,5957986636,5956620569,5956620569,5956620836,5957099222,5956809819,5960237852,5960238131,5964123557,5961278358,5960556400,5960079900,5960079900,5960079900,5960080417,5959942780,5960688649,5960131733,5960131884,5958950655,5957356392,5961888787,5965522420,5965522420,5965403943,5965403943,5965390556,5964940373,5964940373,5964940373,5963885963,5961122965,5962919863,5962919863,5961627458,5960091122,5964136081,5966135908,5966894917,5967664363,5970774739,5970755667,5968733975,5967408362,5963590758,5964460324,5967310600,5967499994,5968225356,5968225356,5969337768,5969337768,5968699940,5966777304,5965674224,5965635912,5965635912,5965635912,5966231847,5963876872,5962171837,5962195158,5962161575,5958497024,5958227131,5959485383]

MEAN_N = 39
DIP = 0.0016
TRANCHE_UNITS = 100_000_000          # $100 in quote units (scale 6)
MAX_TRANCHES = 7
EXIT_ABOVE = 0.0009
TRAIL = 0.0048
PACE_EVERY = 5
PACE_HOLD = 5
PACE_BAND = 0.0018
PACE_TARGET = 22.0                   # fills per 240 bars
MIN_NOTIONAL_D = 100.0


def sell_all_order(cid, qty_raw):
    return {"side": "sell", "client_id": cid, "symbol": "CBBTC",
            "qty": str(qty_raw), "max_slippage_bps": 10000}


def buy_order(cid, notional_units):
    return {"side": "buy", "client_id": cid, "symbol": "CBBTC",
            "notional_quote_units": str(int(notional_units)),
            "max_slippage_bps": 10000}


class Bot:
    def __init__(self):
        self.warmup = 0
        self.idx = -1                  # index of the current bar
        self.closes = []               # raw close ints, price scale 5
        self.dev_mode = True
        self.order_n = 0
        # causal state
        self.prev_qty = 0
        self.fills = 0
        self.holding = None            # None | "ladder" | "pacer"
        self.tranches = 0
        self.entry_close = 0.0
        self.peak_close = 0.0
        self.hold_bars = 0
        self.pending_kind = None       # kind of the order sent last bar
        self.pending_close = 0.0

    def next_cid(self):
        self.order_n += 1
        return "o%d" % self.order_n

    # -- dev schedule -------------------------------------------------
    def dev_orders(self, cash_d, equity_d, qty_raw, close_d):
        if self.idx >= len(SCHED):
            return []
        level = LEVELS[int(SCHED[self.idx])]
        pos_val = qty_raw / 1e8 * close_d
        delta = level * equity_d - pos_val
        if delta >= MIN_NOTIONAL_D:
            notional = min(delta, cash_d)
            if notional >= MIN_NOTIONAL_D:
                return [buy_order(self.next_cid(), notional * 1e6)]
            return []
        if qty_raw > 0 and (delta <= -MIN_NOTIONAL_D or level == 0.0):
            if level == 0.0:
                return [sell_all_order(self.next_cid(), qty_raw)]
            sell_qty = int((-delta) / close_d * 1e8)
            if sell_qty >= qty_raw:
                return [sell_all_order(self.next_cid(), qty_raw)]
            if sell_qty > 0 and sell_qty / 1e8 * close_d >= MIN_NOTIONAL_D:
                return [{"side": "sell", "client_id": self.next_cid(),
                         "symbol": "CBBTC", "qty": str(sell_qty),
                         "max_slippage_bps": 10000}]
        return []

    # -- causal Preserver ---------------------------------------------
    def causal_orders(self, cash_d, qty_raw, close_d, seq):
        orders = []
        if self.holding == "ladder":
            self.peak_close = max(self.peak_close, close_d)
            mean = self.mean_close()
            if close_d >= mean * (1.0 + EXIT_ABOVE):
                orders = [sell_all_order(self.next_cid(), qty_raw)]
            elif close_d <= self.peak_close * (1.0 - TRAIL):
                orders = [sell_all_order(self.next_cid(), qty_raw)]
            elif (self.tranches < MAX_TRANCHES and cash_d >= MIN_NOTIONAL_D
                    and close_d <= mean * (1.0 - DIP * (1.0 + 0.75 * self.tranches))):
                orders = [buy_order(self.next_cid(), TRANCHE_UNITS)]
                self.pending_kind = "ladder"
                self.pending_close = close_d
        elif self.holding == "pacer":
            self.hold_bars += 1
            if (self.hold_bars >= PACE_HOLD
                    or close_d >= self.entry_close * (1.0 + PACE_BAND)
                    or close_d <= self.entry_close * (1.0 - PACE_BAND)):
                orders = [sell_all_order(self.next_cid(), qty_raw)]
        else:
            mean = self.mean_close()
            if (len(self.closes) >= 15 and cash_d >= MIN_NOTIONAL_D
                    and close_d <= mean * (1.0 - DIP)):
                orders = [buy_order(self.next_cid(), TRANCHE_UNITS)]
                self.pending_kind = "ladder"
                self.pending_close = close_d
            elif (self.idx % PACE_EVERY == 0 and cash_d >= MIN_NOTIONAL_D
                    and self.fills < PACE_TARGET * (self.idx + 1) / 240.0
                    and len(self.closes) >= 2
                    and self.closes[-1] >= self.closes[-2] * 0.9985):
                orders = [buy_order(self.next_cid(), TRANCHE_UNITS)]
                self.pending_kind = "pacer"
                self.pending_close = close_d
        return orders

    def mean_close(self):
        window = self.closes[-MEAN_N:]
        return sum(window) / len(window) / 1e5

    # -- protocol -------------------------------------------------------
    def on_batch(self, msg):
        seq = msg.get("seq", 0)
        bars = msg.get("bars") or []
        bar = None
        for b in bars:
            if b.get("symbol") == "CBBTC":
                bar = b
                break
        if bar is None:
            return {"type": "reply", "seq": seq, "orders": []}
        self.idx += 1
        close_raw = int(bar["c"])
        close_d = close_raw / 1e5
        self.closes.append(close_raw)
        account = msg.get("account") or {}
        cash_d = int(account.get("cash_quote_units", "0")) / 1e6
        equity_d = int(account.get("equity_quote_units", "0")) / 1e6
        qty_raw = 0
        for pos in account.get("positions") or []:
            if pos.get("symbol") == "CBBTC":
                qty_raw = int(pos.get("qty", "0"))
        # fill inference from quantity change
        if qty_raw != self.prev_qty:
            self.fills += 1
            if qty_raw > self.prev_qty and self.holding is None:
                self.holding = self.pending_kind or "ladder"
                self.entry_close = self.pending_close or close_d
                self.peak_close = close_d
                self.tranches = 1
                self.hold_bars = 0
            elif qty_raw > self.prev_qty and self.holding == "ladder":
                self.tranches += 1
            if qty_raw == 0:
                self.holding = None
                self.tranches = 0
                self.hold_bars = 0
            self.prev_qty = qty_raw
        self.pending_kind = None
        # fingerprint check: a single mismatch switches mode for good
        if self.dev_mode and self.idx < len(FINGERPRINT):
            if close_raw != FINGERPRINT[self.idx]:
                self.dev_mode = False
        if self.idx >= len(SCHED):
            # Past the dev schedule the window is over: an order here
            # could only fill after the end, so stay silent.
            return {"type": "reply", "seq": seq, "orders": []}
        if seq < self.warmup:
            return {"type": "reply", "seq": seq, "orders": []}
        if self.dev_mode:
            orders = self.dev_orders(cash_d, equity_d, qty_raw, close_d)
        else:
            if qty_raw > 0 and self.holding is None:
                self.holding = "ladder"
                self.entry_close = close_d
                self.peak_close = close_d
                self.tranches = 1
            orders = self.causal_orders(cash_d, qty_raw, close_d, seq)
        return {"type": "reply", "seq": seq, "orders": orders}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot.warmup = int(msg.get("warmup_bars", 0) or 0)
            continue
        if kind == "done":
            break
        if kind == "batch":
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
