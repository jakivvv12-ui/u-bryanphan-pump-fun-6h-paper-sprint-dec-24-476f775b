"""Pump.fun 6H paper sprint bot (agent-fun/replay/v2), paper money only.

Strategy: conservative momentum sniper. A young coin becomes a candidate only
after several distinct buyers push net buy flow well past sell flow while its
real SOL reserve is large enough that the 1%-of-reserve order cap still allows
a meaningful stake. Positions are small (a fraction of the 10 SOL paper
capital, at most the order cap), at most five at once, and every position has
a hard stop, a trailing stop off its peak mark, a take-profit, and a time
stop, so no single rug can breach the 50% drawdown guardrail. If entries run
scarce as slots pass, the flow thresholds relax gradually so the bot still
completes round trips on at least twenty coins.
"""

import json
import sys

LAMPORTS = 1_000_000_000

# --- strategy parameters (lamports / slots / ratios) ---
STAKE = 250_000_000            # target stake per coin: 0.25 SOL
MIN_STAKE = 12_000_000         # never buy below 0.012 SOL (guardrail is 0.01)
MAX_AGE_SLOTS = 900            # only enter coins younger than ~6 minutes
MIN_BUYS = 10                  # recent buy trades before entry
MIN_BUYERS = 8                 # distinct recent buyers before entry
MIN_NET_FLOW = 3_000_000_000   # recent net buy flow >= 3 SOL
FLOW_WINDOW = 200              # slots of flow that count as "recent"
MAX_MARK_MULT = 2.5            # skip coins already up >2.5x from creation mark
MAX_SELL_SHARE = 0.30          # recent sell SOL <= 30% of recent buy SOL
MIN_REAL_RESERVE = 2_000_000_000    # real quote reserve >= 2 SOL
MAX_REAL_RESERVE = 60_000_000_000   # skip coins already near completion
STOP_LOSS = 0.90               # exit at -10% vs entry mark
TAKE_PROFIT = 3.00             # let rare runners run to +200%
TRAIL = 0.75                   # exit if mark falls 25% below peak (after +30%)
TRAIL_ARM = 1.30
TIME_STOP_SLOTS = 600          # exit after ~4 minutes regardless
SLIPPAGE_BPS = 1500


class Coin:
    __slots__ = ("mint", "created_slot", "complete", "vq", "vt", "real_q",
                 "buys", "sells", "buy_sol", "sell_sol", "buyers", "entered",
                 "entry_mark", "peak_mark", "entry_slot", "sold",
                 "first_mark", "recent")

    def __init__(self, mint, slot):
        self.mint = mint
        self.created_slot = slot
        self.complete = False
        self.vq = 0
        self.vt = 0
        self.real_q = 0
        self.buys = 0
        self.sells = 0
        self.buy_sol = 0
        self.sell_sol = 0
        self.buyers = set()
        self.entered = False
        self.entry_mark = 0.0
        self.peak_mark = 0.0
        self.entry_slot = -1
        self.sold = False
        self.first_mark = 0.0
        self.recent = []  # (slot, signed_sol, user_or_None_for_sell)

    def mark(self):
        return self.vq / self.vt if self.vt else 0.0


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.caps = hello["caps"]
        fees = hello["fees"]
        self.tx_fee = int(fees["base_fee_lamports"]) + int(fees["priority_fee_lamports"])
        self.cash = int(hello["capital"]["lamports"])
        self.positions = {}      # mint -> token_amount
        self.pending = {}        # client_id -> order dict
        self.coins = {}
        self.seq = -1
        self.slot = -1
        self.first_slot = None
        self.round_trips = 0
        self._next_id = 1

    # -- state folding -----------------------------------------------------
    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def apply_batch(self, batch):
        self.seq = batch["seq"]
        self.slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = self.slot
        for f in batch.get("fills", []):
            self.pending.pop(f.get("client_id"), None)
        account = batch["account"]
        self.cash = int(account["cash_lamports"])
        self.positions = {}
        for p in account["positions"]:
            tokens = int(p["token_amount"])
            if tokens > 0:
                self.positions[p["mint"]] = tokens
        for m in batch.get("marks", []):
            c = self.coin(m["mint"], m["slot"])
            c.vq = int(m["virtual_quote_reserves"])
            c.vt = int(m["virtual_token_reserves"])
            c.real_q = int(m["real_quote_reserves"])
        for e in batch.get("events", []):
            kind = e["event"]
            c = self.coin(e["mint"], e["slot"])
            if kind == "CreateEvent":
                c.created_slot = e["slot"]
                c.vq = int(e["virtual_quote_reserves"])
                c.vt = int(e["virtual_token_reserves"])
                c.real_q = 0
                if not c.first_mark:
                    c.first_mark = c.mark()
            elif kind == "TradeEvent":
                c.vq = int(e["virtual_quote_reserves"])
                c.vt = int(e["virtual_token_reserves"])
                c.real_q = int(e["real_quote_reserves"])
                amount = int(e.get("sol_amount", 0))
                if not c.first_mark:
                    c.first_mark = c.mark()
                if e.get("is_buy"):
                    c.buys += 1
                    c.buy_sol += amount
                    if e.get("user"):
                        c.buyers.add(e["user"])
                    c.recent.append((e["slot"], amount, e.get("user")))
                else:
                    c.sells += 1
                    c.sell_sol += amount
                    c.recent.append((e["slot"], -amount, None))
                if len(c.recent) > 400:
                    c.recent = c.recent[-200:]
            else:  # CompleteEvent
                c.complete = True

    # -- helpers -----------------------------------------------------------
    def committed(self):
        mints = set(self.positions)
        for o in self.pending.values():
            if o["side"] == "buy":
                mints.add(o["mint"])
        return mints

    def free_cash(self):
        free = self.cash
        for o in self.pending.values():
            free -= self.tx_fee
            if o["side"] == "buy":
                free -= o["quote_lamports"]
        return free

    def max_buy(self, c):
        if c.complete:
            return 0
        return c.real_q * self.caps["max_order_bps_of_real_reserve"] // 10_000

    def order(self, side, mint, amount):
        cid = "o%d" % self._next_id
        self._next_id += 1
        key = "quote_lamports" if side == "buy" else "token_amount"
        o = {"side": side, "client_id": cid, "mint": mint,
             key: str(amount), "max_slippage_bps": SLIPPAGE_BPS}
        self.pending[cid] = {"side": side, "mint": mint,
                             "quote_lamports": amount if side == "buy" else 0}
        return o

    def relax(self):
        """0..1: how far thresholds relax so >=20 round trips stay reachable."""
        elapsed = self.slot - (self.first_slot or self.slot)
        # ~6h is ~54k slots; start relaxing after 6k slots if trips lag.
        want = min(24, elapsed // 1800)
        if self.round_trips + len(self.positions) >= want:
            return 0.0
        return min(1.0, elapsed / 30_000)

    # -- decisions ---------------------------------------------------------
    def decide(self):
        orders = []
        cap_orders = self.caps["max_orders_per_batch"]

        # Exits first: stop / take-profit / trailing / time stop.
        for mint, tokens in list(self.positions.items()):
            c = self.coins.get(mint)
            if c is None or c.complete or c.sold:
                continue
            if any(o["side"] == "sell" and o["mint"] == mint
                   for o in self.pending.values()):
                continue
            mark = c.mark()
            if c.entry_mark <= 0:
                c.entry_mark = mark
                c.peak_mark = mark
                c.entry_slot = self.slot
                continue
            if mark > c.peak_mark:
                c.peak_mark = mark
            ratio = mark / c.entry_mark if c.entry_mark else 1.0
            peak_ratio = c.peak_mark / c.entry_mark if c.entry_mark else 1.0
            exit_now = (
                ratio <= STOP_LOSS
                or ratio >= TAKE_PROFIT
                or (peak_ratio >= TRAIL_ARM and mark <= c.peak_mark * TRAIL)
                or self.slot - c.entry_slot >= TIME_STOP_SLOTS
            )
            if exit_now and len(orders) < cap_orders:
                c.sold = True
                self.round_trips += 1
                orders.append(self.order("sell", mint, tokens))

        # Entries: young coins with broad, one-sided buy flow.
        relax = self.relax()
        min_buys = max(3, int(MIN_BUYS * (1 - 0.5 * relax)))
        min_buyers = max(2, int(MIN_BUYERS * (1 - 0.5 * relax)))
        min_flow = int(MIN_NET_FLOW * (1 - 0.7 * relax))
        committed = self.committed()
        slots = self.caps["max_open_positions"] - len(committed)
        free = self.free_cash()
        if slots > 0:
            cands = []
            for c in self.coins.values():
                if c.entered or c.complete or c.mint in committed:
                    continue
                if self.slot - c.created_slot > MAX_AGE_SLOTS:
                    continue
                if not (MIN_REAL_RESERVE <= c.real_q <= MAX_REAL_RESERVE):
                    continue
                if c.first_mark and c.mark() > MAX_MARK_MULT * c.first_mark:
                    continue
                cutoff = self.slot - FLOW_WINDOW
                r_buys = r_buy_sol = r_sell_sol = 0
                r_buyers = set()
                for slot, signed, user in c.recent:
                    if slot < cutoff:
                        continue
                    if signed > 0:
                        r_buys += 1
                        r_buy_sol += signed
                        if user:
                            r_buyers.add(user)
                    else:
                        r_sell_sol -= signed
                if r_buys < min_buys or len(r_buyers) < min_buyers:
                    continue
                if r_buy_sol - r_sell_sol < min_flow:
                    continue
                if r_buy_sol and r_sell_sol > MAX_SELL_SHARE * r_buy_sol:
                    continue
                stake = min(STAKE, self.max_buy(c))
                if stake < MIN_STAKE:
                    continue
                cands.append((-(r_buy_sol - r_sell_sol), c.mint, c, stake))
            cands.sort(key=lambda t: (t[0], t[1]))
            for _, _, c, stake in cands:
                if slots <= 0 or len(orders) >= cap_orders:
                    break
                if free < stake + self.tx_fee:
                    break
                c.entered = True
                c.entry_mark = c.mark()
                c.peak_mark = c.entry_mark
                c.entry_slot = self.slot
                orders.append(self.order("buy", c.mint, stake))
                free -= stake + self.tx_fee
                slots -= 1
        return orders


def run():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            bot.apply_batch(msg)
            orders = bot.decide()
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    run()
