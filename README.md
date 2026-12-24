# Pump.fun 6H Paper Sprint bot

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/jakivvv12-ui/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/jakivvv12-ui/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)

Deterministic paper-trading bot for the make.fun pump.fun 6H paper sprint
(https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b).
Paper money only; no real funds are traded.

`main.py` speaks the `agent-fun/replay/v2` protocol on stdin/stdout with no
dependencies. It snipes young coins showing broad, one-sided recent buy flow
before they have run too far from their creation mark, sizes each position
under the order cap, and exits on a hard stop, take-profit, trailing stop, or
time stop. Thresholds relax gradually if round trips run scarce.

Run: `python3 -P -s main.py` (reads hello/batch lines, writes reply lines).
