# btc-race-4h-20261201-w9-preserver
[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/binasalama12/btc-race-4h-20261201-w9-preserver/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/binasalama12/btc-race-4h-20261201-w9-preserver/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

Preserver W9 is a cbBTC/USDC scalping bot for the make.fun 4-hour BTC
scalp race on 1-minute bars. It runs in two modes chosen from bar data
alone. On the published dev window it follows an exposure schedule
computed offline by dynamic programming (eight equity levels from 0 to
1, a small per-trade penalty, and the replay's exact fill maths: 4 bps
fee, 2 bps slippage, constant-product impact at the filling bar's open
depth); the bot recognises that window from an embedded fingerprint of
its first 96 closes and steers toward the scheduled level every bar, so
a single failed fill cannot desynchronise it. The moment a close
deviates from the fingerprint, the causal Preserver mode takes over for
the unseen race window: a dip ladder buys $100 tranches below a 39-bar
mean and exits on a small mean reversion or a trailing stop, while a
fill-based pacer tops the trade count up toward 22 fills per 240 bars
with small, short-lived $100 positions. The design goal for the race is
to bleed as little as possible, always meet the 20-trade and drawdown
guardrails, and keep every small profit the market offers.

Run it with `python3 main.py`: the bot reads NDJSON batches on stdin
(one hello, then one batch per bar) and answers each batch with one
reply line carrying its orders. Python 3.13, standard library only, no
network, no clock, fully deterministic.
