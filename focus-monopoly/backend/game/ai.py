"""AI 对手：规则树，不做搜索。

AI 遵守与人类完全相同的经济规则，不在骰子上作弊；强度只通过起始资金
系数与「保留现金」阈值调节。
"""

from __future__ import annotations

from .board import BOARD
from . import economy

STYLES = {
    "conservative": {"reserve": 400, "mult": 1.1, "build_cash": 500},
    "balanced":     {"reserve": 300, "mult": 1.25, "build_cash": 350},
    "aggressive":   {"reserve": 150, "mult": 1.6, "build_cash": 200},
}


def valuation(player, sq) -> float:
    """愿意为一块地付出的上限。同组已有地产时溢价。"""
    base = sq.price
    if sq.kind == "property":
        owned = sum(1 for i in economy.group_ids(sq.group) if i in player.props)
        if owned:
            base *= 1.6 + 0.2 * owned
    elif sq.kind == "railroad":
        own = sum(1 for i in range(40) if i in player.props and BOARD[i].kind == "railroad")
        base *= 1.2 + 0.3 * own
    return base


def should_buy(player, sq, style: str = "balanced") -> bool:
    cfg = STYLES.get(style, STYLES["balanced"])
    if player.cash < sq.price:
        return False
    if player.cash - sq.price < cfg["reserve"] * 0.5:
        return False
    return sq.price <= valuation(player, sq) * cfg["mult"]


def choose_build(player, style: str = "balanced"):
    """返回最值得建设的一格，没有则 None。"""
    cfg = STYLES.get(style, STYLES["balanced"])
    if player.cash < cfg["build_cash"]:
        return None

    best = None
    best_score = -1.0
    for idx in list(player.props.keys()):
        sq = BOARD[idx]
        ok, _ = economy.can_build(player, sq, None)
        if not ok:
            continue
        level = player.props[idx].get("level", 0)
        score = sq.rents[level + 1] - sq.rents[level]
        if score > best_score:
            best, best_score = idx, score
    return best
