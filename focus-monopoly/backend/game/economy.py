"""经济规则：租金、垄断、建设、抵押、资产估值。"""

from __future__ import annotations

from .board import BOARD, GROUPS, PROPERTY_IDS, RAILROAD_IDS, UTILITY_IDS

RAILROAD_RENT = {1: 25, 2: 50, 3: 100, 4: 200}
UTILITY_MULT = {1: 4, 2: 10}


def group_ids(group: str) -> list[int]:
    return [s.idx for s in BOARD if s.group == group]


def owns_group(player, group: str) -> bool:
    ids = group_ids(group)
    return bool(ids) and all(i in player.props for i in ids)


def rent_for(sq, owner, dice: int) -> tuple[int, str]:
    """返回 (租金, 说明)。抵押中的地产不收租。"""
    if sq.idx not in owner.props:
        return 0, "无主"

    st = owner.props[sq.idx]
    if st.get("mortgaged"):
        return 0, "已抵押，不收租"

    if sq.kind == "property":
        level = st.get("level", 0)
        if level > 0:
            return sq.rents[level], f"{level} 级建筑"
        base = sq.rents[0]
        if owns_group(owner, sq.group):
            return base * 2, "垄断，空地租金翻倍"
        return base, "空地"

    if sq.kind == "railroad":
        n = sum(1 for i in RAILROAD_IDS if i in owner.props)
        return RAILROAD_RENT.get(n, 25), f"持有 {n} 座车站"

    if sq.kind == "utility":
        n = sum(1 for i in UTILITY_IDS if i in owner.props)
        mult = UTILITY_MULT.get(n, 4)
        return dice * mult, f"骰点 {dice} × {mult}"

    return 0, ""


def can_build(player, sq, all_owners) -> tuple[bool, str]:
    """均匀建设：同组内房屋数差不得超过 1。"""
    if sq.kind != "property":
        return False, "该格不可建设"
    if sq.idx not in player.props:
        return False, "尚未拥有该地产"
    if player.props[sq.idx].get("mortgaged"):
        return False, "抵押中，不能建设"
    if not owns_group(player, sq.group):
        return False, "尚未集齐同色组"

    level = player.props[sq.idx].get("level", 0)
    if level >= 5:
        return False, "已建成酒店"

    for i in group_ids(sq.group):
        if i not in player.props:
            return False, "同组内有地产未持有"
        if player.props[i].get("mortgaged"):
            return False, "同组内有地产处于抵押状态"
        if player.props[i].get("level", 0) < level:
            return False, "需先补齐同组内较低等级的建筑"

    if player.cash < sq.house_cost:
        return False, "现金不足"
    return True, ""


def can_mortgage(player, idx: int) -> tuple[bool, str]:
    if idx not in player.props:
        return False, "未持有"
    st = player.props[idx]
    if st.get("mortgaged"):
        return False, "已抵押"
    if st.get("level", 0) > 0:
        return False, "需先拆除建筑"
    return True, ""


def mortgage_value(price: int) -> int:
    return price // 2


def redeem_cost(price: int) -> int:
    return int(round(price * 0.55))


def building_value(player) -> int:
    total = 0
    for idx, st in player.props.items():
        sq = BOARD[idx]
        lv = st.get("level", 0)
        if lv and sq.house_cost:
            total += lv * sq.house_cost
    return total


def property_value(player, idx: int) -> int:
    sq = BOARD[idx]
    st = player.props.get(idx, {})
    v = 0 if st.get("mortgaged") else sq.price
    if st.get("level"):
        v += st["level"] * sq.house_cost
    return v


def total_asset(player) -> int:
    return player.cash + sum(property_value(player, i) for i in player.props)


def net_worth(player) -> int:
    """用于排名：现金 + 地产（抵押按 0.5 计）+ 建筑。"""
    cash = player.cash
    for idx, st in player.props.items():
        sq = BOARD[idx]
        cash += sq.price * (0.5 if st.get("mortgaged") else 1.0)
        cash += st.get("level", 0) * sq.house_cost * 0.5
    return int(cash)
