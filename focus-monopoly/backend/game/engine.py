"""回合引擎：棋盘状态的唯一权威。

放在服务端而非前端，原因很直接：骰点由脑机判定决定，如果判定在前端做，
打开浏览器控制台改个变量就能一直掷 6。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from . import ai as ai_mod
from . import economy
from .board import BOARD, GO_SALARY, JAIL_POS, START_CASH, board_payload
from .cards import CHANCE, CHEST

COLORS = ["#2F6FEB", "#E0653B", "#3E9E62", "#B05BC4"]


@dataclass
class Player:
    pid: int
    name: str
    is_ai: bool = False
    style: str = "balanced"
    cash: int = START_CASH
    pos: int = 0
    props: dict = field(default_factory=dict)   # idx -> {"level": int, "mortgaged": bool}
    in_jail: bool = False
    jail_turns: int = 0
    jail_cards: int = 0
    alive: bool = True
    color: str = "#2F6FEB"

    def to_dict(self):
        return {
            "pid": self.pid, "name": self.name, "isAi": self.is_ai,
            "cash": self.cash, "pos": self.pos, "alive": self.alive,
            "inJail": self.in_jail, "jailTurns": self.jail_turns,
            "jailCards": self.jail_cards, "color": self.color,
            "netWorth": economy.net_worth(self),
            "propCount": len(self.props),
            "props": {str(k): v for k, v in self.props.items()},
        }


class GameEngine:
    def __init__(self, cfg: dict | None = None, seed: int | None = None,
                 n_ai: int = 2, difficulty: str = "normal"):
        self.cfg = cfg or {}
        self.rng = random.Random(seed)
        self.players = [Player(0, "你", False, color=COLORS[0])]
        names = ["AI-阿尔法", "AI-贝塔", "AI-伽马"]
        styles = ["balanced", "aggressive", "conservative"]
        for i in range(n_ai):
            self.players.append(Player(i + 1, names[i % 3], True, styles[i % 3],
                                       color=COLORS[(i + 1) % 4]))

        factor = {"easy": 0.85, "normal": 1.0, "hard": 1.2}.get(difficulty, 1.0)
        for p in self.players[1:]:
            p.cash = int(START_CASH * factor)

        self.max_rounds = int(self.cfg.get("max_rounds", 60))
        self.turn_idx = 0
        self.round = 1
        self.turn_no = 0
        self.phase = "AWAIT_ROLL"     # AWAIT_ROLL / AWAIT_BUY / END_TURN / GAME_OVER
        self.dice = 0
        self.pending: dict | None = None
        self.rest_pending: int = 0        # 待结算的疲劳恢复量（免费停车 / 监狱停留）
        self.winner: int | None = None
        self.last_roll: dict | None = None
        self.log: list[dict] = []
        self._seq = 0
        self._chance = list(range(len(CHANCE)))
        self._chest = list(range(len(CHEST)))
        self.rng.shuffle(self._chance)
        self.rng.shuffle(self._chest)
        self.log_line("对局开始，每人 ¥%d 起始资金" % START_CASH)

    # ------------------------------------------------------------------ 工具
    @property
    def current(self) -> Player:
        return self.players[self.turn_idx]

    def log_line(self, text: str, kind: str = "info"):
        self._seq += 1
        self.log.append({"seq": self._seq, "text": text, "kind": kind})
        if len(self.log) > 120:
            del self.log[:40]

    def owner_of(self, idx: int) -> Player | None:
        for p in self.players:
            if idx in p.props:
                return p
        return None

    def alive_players(self) -> list[Player]:
        return [p for p in self.players if p.alive]

    # ------------------------------------------------------------------ 掷骰
    def apply_roll(self, dice: int, detail: dict | None = None) -> list[dict]:
        if self.phase != "AWAIT_ROLL" or self.winner is not None:
            return []

        p = self.current
        dice = max(1, min(6, int(dice)))
        self.dice = dice
        self.last_roll = detail or {}
        self.last_roll["dice"] = dice
        self.log_line(f"{p.name} 掷出 {dice} 点", "roll")

        if p.in_jail:
            if dice >= 5:
                p.in_jail = False
                p.jail_turns = 0
                self.log_line(f"{p.name} 出狱成功")
            else:
                p.jail_turns += 1
                if p.jail_turns >= 3:
                    self._pay(p, 50, None, "出狱罚金")
                    p.in_jail = False
                    p.jail_turns = 0
                    self.log_line("三回合未出狱，缴纳 ¥50 后出狱，本回合不移动", "money")
                else:
                    self.log_line(f"{p.name} 未通过出狱判定（{dice} < 5），继续留在监狱（疲劳 −30）")
                    self.rest_pending = 30
                self.phase = "END_TURN"
                return []

        self._move_steps(p, dice)
        if self.phase != "AWAIT_BUY":
            self.phase = "END_TURN"
        return []

    # ------------------------------------------------------------------ 移动
    def _move_steps(self, p: Player, steps: int):
        start = p.pos
        p.pos = (p.pos + steps) % 40
        if p.pos < start:
            p.cash += GO_SALARY
            self.log_line(f"{p.name} 经过起点，领取 ¥{GO_SALARY}", "money")
        self.log_line(f"{p.name} 移动 {steps} 格，到达「{BOARD[p.pos].name}」")
        self._land(p, 0)

    def _move_to(self, p: Player, idx: int, collect_go: bool = True):
        if collect_go and idx < p.pos:
            p.cash += GO_SALARY
            self.log_line(f"{p.name} 经过起点，领取 ¥{GO_SALARY}", "money")
        p.pos = idx % 40
        self.log_line(f"{p.name} 移动到「{BOARD[p.pos].name}」")
        self._land(p, 1)

    # ------------------------------------------------------------------ 落点
    def _land(self, p: Player, depth: int):
        sq = BOARD[p.pos]

        if sq.kind in ("property", "railroad", "utility"):
            owner = self.owner_of(sq.idx)
            if owner is None:
                if p.cash >= sq.price:
                    self.pending = {"type": "buy", "idx": sq.idx}
                    self.phase = "AWAIT_BUY"
                    self.log_line(f"「{sq.name}」无主，可花 ¥{sq.price} 购入")
                else:
                    self.log_line(f"「{sq.name}」价格 ¥{sq.price}，现金不足，放弃")
            elif owner.pid == p.pid:
                self.log_line(f"「{sq.name}」是自己的地产")
            else:
                rent, why = economy.rent_for(sq, owner, self.dice)
                if rent <= 0:
                    self.log_line(f"「{sq.name}」{why}")
                else:
                    self._pay(p, rent, owner, f"租金（{why}）")
            return

        if sq.kind == "tax":
            self._pay(p, sq.tax, None, sq.name)
            return

        if sq.kind == "chance":
            self._draw(p, CHANCE, self._chance, depth)
            return

        if sq.kind == "chest":
            self._draw(p, CHEST, self._chest, depth)
            return

        if sq.kind == "gotojail":
            p.pos = JAIL_POS
            p.in_jail = True
            p.jail_turns = 0
            self.log_line(f"{p.name} 被送进监狱")
            return

        if sq.kind == "free":
            self.log_line(f"{p.name} 停在免费停车，本回合无事发生，疲劳 −40")
            self.rest_pending = 40
            return

    # ------------------------------------------------------------------ 卡牌
    def _draw(self, p: Player, deck: list, order: list[int], depth: int):
        i = order.pop(0)
        order.append(i)
        card = deck[i]
        self.log_line(f"{p.name} 抽到：{card['text']}", "card")
        eff = card["effect"]
        kind = eff["kind"]

        if kind == "cash":
            if eff["delta"] >= 0:
                p.cash += eff["delta"]
                self.log_line(f"收入 ¥{eff['delta']}", "money")
            else:
                self._pay(p, -eff["delta"], None, card["text"])
        elif kind == "move_to":
            self._move_to(p, eff["pos"], eff.get("collect_go", True))
        elif kind == "nearest":
            target = eff["target"]
            ids = [s.idx for s in BOARD if s.kind == target]
            nxt = min(ids, key=lambda i: (i - p.pos) % 40)
            self._move_to(p, nxt, True)
        elif kind == "per_building":
            total = 0
            for idx, st in p.props.items():
                lv = st.get("level", 0)
                total += eff["hotel"] if lv >= 5 else eff["house"] * lv
            if total:
                self._pay(p, total, None, f"{card['text']}（{total}）")
            else:
                self.log_line("没有建筑，无需支付")
        elif kind == "jail_card":
            p.jail_cards += 1
        elif kind == "back":
            p.pos = (p.pos - eff["n"]) % 40
            self.log_line(f"{p.name} 后退至「{BOARD[p.pos].name}」")
            self._land(p, depth + 1)
        elif kind == "go_to_jail":
            p.pos = JAIL_POS
            p.in_jail = True
            p.jail_turns = 0
            self.log_line(f"{p.name} 被送进监狱")
        elif kind == "collect_each":
            got = 0
            for other in self.alive_players():
                if other.pid == p.pid:
                    continue
                self._pay(other, eff["amount"], p, "董事会决议")
                got += eff["amount"]
            self.log_line(f"{p.name} 共收到 ¥{got}", "money")

    # ------------------------------------------------------------------ 金钱
    def _pay(self, payer: Player, amount: int, to: Player | None, reason: str):
        amount = int(amount)
        if amount <= 0:
            return
        if payer.cash < amount:
            self._raise_funds(payer, amount)
        if payer.cash < amount:
            self._bankrupt(payer, to)
            return
        payer.cash -= amount
        if to is not None:
            to.cash += amount
            self.log_line(f"{payer.name} 支付 ¥{amount} 给 {to.name}（{reason}）", "money")
        else:
            self.log_line(f"{payer.name} 支付 ¥{amount}（{reason}）", "money")

    def _raise_funds(self, p: Player, need: int):
        """先拆房、再抵押，尽量凑够现金。"""
        guard = 0
        while p.cash < need and guard < 60:
            guard += 1
            sold = False
            for idx, st in list(p.props.items()):
                if st.get("level", 0) > 0:
                    st["level"] -= 1
                    p.cash += BOARD[idx].house_cost // 2
                    self.log_line(f"{p.name} 拆除 {BOARD[idx].name} 一级建筑，回收 ¥{BOARD[idx].house_cost // 2}", "money")
                    sold = True
                    break
            if sold:
                continue
            for idx, st in list(p.props.items()):
                if not st.get("mortgaged") and st.get("level", 0) == 0:
                    st["mortgaged"] = True
                    p.cash += economy.mortgage_value(BOARD[idx].price)
                    self.log_line(f"{p.name} 抵押 {BOARD[idx].name}", "money")
                    sold = True
                    break
            if not sold:
                break

    def _bankrupt(self, p: Player, creditor: Player | None):
        p.alive = False
        self.log_line(f"{p.name} 破产出局", "danger")
        for idx, st in list(p.props.items()):
            if creditor is not None and creditor.alive:
                creditor.props[idx] = st
            p.props.pop(idx, None)
        if creditor is not None and creditor.alive:
            creditor.cash += max(0, p.cash)
        p.cash = 0
        self.check_over()

    # ------------------------------------------------------------------ 玩家动作
    def buy(self) -> bool:
        if self.phase != "AWAIT_BUY" or not self.pending:
            return False
        idx = self.pending["idx"]
        sq = BOARD[idx]
        p = self.current
        if p.cash < sq.price:
            return False
        p.cash -= sq.price
        p.props[idx] = {"level": 0, "mortgaged": False}
        self.log_line(f"{p.name} 购入「{sq.name}」，支付 ¥{sq.price}", "money")
        self.pending = None
        self.phase = "END_TURN"
        return True

    def decline(self):
        if self.phase != "AWAIT_BUY":
            return
        idx = self.pending["idx"] if self.pending else None
        self.log_line(f"{self.current.name} 放弃购买「{BOARD[idx].name}」（拍卖规则待接入）")
        self.pending = None
        self.phase = "END_TURN"

    def build(self, idx: int) -> bool:
        p = self.current
        if idx not in p.props:
            return False
        sq = BOARD[idx]
        ok, why = economy.can_build(p, sq, None)
        if not ok:
            self.log_line(f"无法建设：{why}")
            return False
        p.cash -= sq.house_cost
        p.props[idx]["level"] = p.props[idx].get("level", 0) + 1
        lv = p.props[idx]["level"]
        name = "酒店" if lv >= 5 else f"{lv} 级"
        self.log_line(f"{p.name} 将「{sq.name}」建设至 {name}，支付 ¥{sq.house_cost}", "money")
        return True

    def mortgage(self, idx: int) -> bool:
        p = self.current
        ok, why = economy.can_mortgage(p, idx)
        if not ok:
            self.log_line(f"无法抵押：{why}")
            return False
        p.props[idx]["mortgaged"] = True
        p.cash += economy.mortgage_value(BOARD[idx].price)
        self.log_line(f"{p.name} 抵押「{BOARD[idx].name}」，获得 ¥{economy.mortgage_value(BOARD[idx].price)}", "money")
        return True

    def redeem(self, idx: int) -> bool:
        p = self.current
        st = p.props.get(idx)
        if not st or not st.get("mortgaged"):
            return False
        cost = economy.redeem_cost(BOARD[idx].price)
        if p.cash < cost:
            self.log_line("现金不足，无法赎回")
            return False
        p.cash -= cost
        st["mortgaged"] = False
        self.log_line(f"{p.name} 赎回「{BOARD[idx].name}」，支付 ¥{cost}", "money")
        return True

    def take_rest(self) -> int:
        """取走本回合待结算的疲劳恢复量（免费停车 / 蹲监狱）。"""
        v = self.rest_pending
        self.rest_pending = 0
        return v

    def finish_by_wealth(self):
        alive = self.alive_players() or self.players
        best = max(alive, key=lambda p: economy.net_worth(p))
        self.winner = best.pid
        self.phase = "GAME_OVER"
        self.log_line(f"达到 {self.max_rounds} 回合上限，{best.name} 以净资产 ¥{economy.net_worth(best)} 领先，对局结束", "danger")

    def end_turn(self):
        if self.phase != "END_TURN" or self.winner is not None:
            return
        self.turn_no += 1
        self.pending = None
        alive = self.alive_players()
        if len(alive) <= 1:
            self.check_over()
            return
        if self.round > self.max_rounds:
            self.finish_by_wealth()
            return
        for step in range(1, len(self.players) + 1):
            nxt = (self.turn_idx + step) % len(self.players)
            if self.players[nxt].alive:
                if nxt <= self.turn_idx:
                    self.round += 1
                self.turn_idx = nxt
                break
        self.phase = "AWAIT_ROLL"

    def check_over(self):
        alive = self.alive_players()
        if len(alive) <= 1:
            self.winner = alive[0].pid if alive else -1
            self.phase = "GAME_OVER"
            name = alive[0].name if alive else "无人"
            self.log_line(f"对局结束，{name} 获胜", "danger")

    # ------------------------------------------------------------------ AI
    def is_ai_turn(self) -> bool:
        return self.current.is_ai and self.winner is None

    def ai_act(self) -> str:
        """执行一步 AI 行为，返回动作名，供服务端做节流。"""
        p = self.current
        if self.phase == "AWAIT_ROLL":
            self.apply_roll(self.rng.randint(1, 6), {"source": "ai"})
            return "roll"
        if self.phase == "AWAIT_BUY" and self.pending:
            idx = self.pending["idx"]
            sq = BOARD[idx]
            if ai_mod.should_buy(p, sq, p.style):
                self.buy()
                return "buy"
            self.decline()
            return "decline"
        if self.phase == "END_TURN":
            idx = ai_mod.choose_build(p, p.style)
            if idx is not None:
                self.build(idx)
                return "build"
            self.end_turn()
            return "end"
        return "idle"

    # ------------------------------------------------------------------ 快照
    def snapshot(self) -> dict:
        return {
            "round": self.round,
            "turnNo": self.turn_no,
            "phase": self.phase,
            "dice": self.dice,
            "current": self.current.pid,
            "pending": self.pending,
            "winner": self.winner,
            "players": [p.to_dict() for p in self.players],
            "log": self.log[-16:],
            "lastRoll": self.last_roll,
            "board": board_payload(),
        }
