"""自检：不开浏览器、不等人敲键盘，把整条链路跑一遍。

    python -m backend.tests.selftest

覆盖六组：棋盘完整性、计分单调性、超时封顶、信号失效、经济规则、整局可结束。
"""

from __future__ import annotations

import math
import random
import sys

from .. import settings
from ..bci.fsm import Phase, RollFSM
from ..bci.scoring import compute, WEIGHTS
from ..game import economy
from ..game.board import BOARD, GO_SALARY, JAIL_POS, PROPERTY_IDS, RAILROAD_IDS, UTILITY_IDS
from ..game.engine import GameEngine, Player

_TOTAL = 0
_FAIL = []


def check(cond, name, detail=""):
    global _TOTAL
    _TOTAL += 1
    if cond:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}  {detail}")
        _FAIL.append(name)


def section(title):
    print(f"\n{title}")


# --------------------------------------------------------------------- 1 棋盘
def test_board():
    section("[1] 棋盘完整性")
    check(len(BOARD) == 40, "共 40 格", f"实际 {len(BOARD)}")
    check(len(PROPERTY_IDS) == 22, "22 块地产", f"实际 {len(PROPERTY_IDS)}")
    check(len(RAILROAD_IDS) == 4, "4 座车站", f"实际 {len(RAILROAD_IDS)}")
    check(len(UTILITY_IDS) == 2, "2 处公用事业", f"实际 {len(UTILITY_IDS)}")

    corners = {0: "go", 10: "jail", 20: "free", 30: "gotojail"}
    ok = all(BOARD[i].kind == k for i, k in corners.items())
    check(ok, "四个角分别是 起点/监狱/免费停车/入狱",
          str({i: BOARD[i].kind for i in corners}))

    expect = {"brown": 2, "lightblue": 3, "pink": 3, "orange": 3,
              "red": 3, "yellow": 3, "green": 3, "darkblue": 2}
    for g, n in expect.items():
        got = sum(1 for s in BOARD if s.group == g)
        check(got == n, f"{g} 组 {n} 块", f"实际 {got}")

    check(all(len(s.rents) == 6 for s in BOARD if s.kind == "property"),
          "每块地产都有 6 档租金（空地/1-4 房/酒店）")

    dup = {s.name for s in BOARD if sum(1 for x in BOARD if x.name == s.name) > 1
           and s.kind not in ("chance", "chest")}
    check(not dup, "地产无重名", str(dup))


# --------------------------------------------------------------------- 2 计分
def _run_roll(cfg, hold_s, ceil_max=88.0, ceil_sag=8.0, sag_time=30.0,
              noise=2.2, seed=7, poor_contact=None):
    """用给定参数跑一次完整检定，返回 roll_result 事件。"""
    c = dict(cfg)
    c["simulator"] = dict(c["simulator"], ceil_max=ceil_max, ceil_sag=ceil_sag,
                          sag_time=sag_time, noise_sd=noise)
    fsm = RollFSM(c, 60.0, 50.0)
    rng = random.Random(seed)
    a, hs, dt, t, holding = 35.0, 0.0, 0.05, 0.0, True

    while t < hold_s + 5:
        if t >= hold_s:
            holding = False
        if holding:
            hs += dt
            ceil = ceil_max - ceil_sag * min(1.0, hs / sag_time)
            a += (ceil - a) * (1 - math.exp(-dt / 0.45))
        else:
            a += (35.0 - a) * (1 - math.exp(-dt / 0.11))
        t += dt
        sqi = 25.0 if (poor_contact and poor_contact[0] <= t <= poor_contact[1]) else 96.0
        s = max(0.0, min(100.0, a + rng.gauss(0.0, noise)))
        for ev in fsm.update(t, s, sqi):
            if ev["type"] in ("roll_result", "roll_void"):
                return ev
    return None


def test_scoring(cfg):
    section("[2] 计分与骰点")
    check(abs(sum(WEIGHTS.values()) - 1.0) < 1e-9, "四分量权重和为 1",
          str(WEIGHTS))

    short = _run_roll(cfg, 5.0)
    long_ = _run_roll(cfg, 12.0)
    check(short and short.get("ok"), "5 秒保持能形成有效检定")
    check(long_ and long_.get("ok"), "12 秒保持能形成有效检定")
    if short and long_ and short.get("ok") and long_.get("ok"):
        check(long_["dice"] >= short["dice"], "保持越久骰点不降低",
              f"5s→{short['dice']}, 12s→{long_['dice']}")
        check(long_["d"] > short["d"], "D 分量随保持时长上升",
              f"{short['d']} → {long_['d']}")
        check(1 <= short["dice"] <= 6, "骰点在 1-6 之间")

    tiny = _run_roll(cfg, 2.0)
    check(tiny and tiny.get("reason") == "too_short", "不足 3 秒判为 too_short",
          str(tiny and tiny.get("reason")))


def test_overload(cfg):
    section("[3] 超时封顶")
    r = _run_roll(cfg, 20.0)
    check(r is not None, "超长保持仍能落骰")
    if r and r.get("ok"):
        check(r["overload"], "标记为超时")
        check(r["dice"] <= 5, "超时骰点封顶为 5（不出 6）", f"dice={r['dice']}")
        check(abs(r["duration"] - 12.0) < 0.2, "时长被截到 T_max=12s",
              f"{r['duration']}")


def test_void(cfg):
    section("[4] 信号失效")
    # 12 秒检定里 6.5 秒接触不良 → 有效率 46% < 60%，应判作废
    r = _run_roll(cfg, 12.0, poor_contact=(3.0, 9.5))
    check(r is not None and r["type"] == "roll_void",
          "整段接触不良 → 检定作废", str(r and r["type"]))
    if r and r["type"] == "roll_void":
        check(r["valid_ratio"] < 0.6, "有效率低于 60%",
              f"{r['valid_ratio']}")


# --------------------------------------------------------------------- 5 经济
def test_economy():
    section("[5] 经济规则")
    p = Player(0, "测试", cash=2000)

    med = BOARD[1]        # 地中海大道 60
    baltic = BOARD[3]     # 波罗的海大道 60
    p.props[med.idx] = {"level": 0, "mortgaged": False}
    rent, why = economy.rent_for(med, p, 6)
    check(rent == 2, "单块空地租金 = 基础值", f"{rent} {why}")

    p.props[baltic.idx] = {"level": 0, "mortgaged": False}
    rent, why = economy.rent_for(med, p, 6)
    check(rent == 4, "集齐同色组后空地租金翻倍", f"{rent} {why}")

    p.props[med.idx]["level"] = 3
    rent, why = economy.rent_for(med, p, 6)
    check(rent == med.rents[3], "有建筑时按建筑档位收租", f"{rent}")

    p.props[med.idx]["level"] = 0
    ok, why = economy.can_build(p, med, None)
    check(ok, f"同组等级齐平时可建设（{why or '满足条件'}）")

    p.props[med.idx]["level"] = 1
    ok, _ = economy.can_build(p, med, None)
    check(not ok, "同组等级不平衡时禁止建设（均匀建设规则）")

    p.props[med.idx]["mortgaged"] = True
    rent, why = economy.rent_for(med, p, 6)
    check(rent == 0, "抵押中的地产不收租", why)
    p.props[med.idx]["mortgaged"] = False

    rr = BOARD[5]
    p.props[rr.idx] = {"level": 0, "mortgaged": False}
    rent, why = economy.rent_for(rr, p, 6)
    check(rent == 25, "持有 1 座车站租金 25", f"{rent} {why}")

    ut = BOARD[12]
    p.props[ut.idx] = {"level": 0, "mortgaged": False}
    rent, why = economy.rent_for(ut, p, 5)
    check(rent == 20, "公用事业租金 = 骰点 × 4", f"{rent} {why}")


# --------------------------------------------------------------------- 6 整局
def test_full_game():
    section("[6] 整局可结束")
    eng = GameEngine({"max_rounds": 80}, seed=2026, n_ai=3, difficulty="normal")

    guard = 0
    while eng.winner is None and guard < 6000:
        guard += 1
        eng.ai_act()
        if eng.phase == "END_TURN":
            eng.take_rest()
            eng.end_turn()

    check(eng.winner is not None, "对局能在回合上限内结束", f"guard={guard}")
    check(eng.round <= 81, "回合数不超过上限", f"round={eng.round}")
    alive = eng.alive_players()
    check(len(alive) >= 1, "至少有一名玩家存活")

    cash_ok = all(p.cash >= 0 for p in eng.players)
    check(cash_ok, "没有出现负现金")

    props = {}
    for p in eng.players:
        for i in p.props:
            props[i] = props.get(i, 0) + 1
    check(all(v == 1 for v in props.values()), "同一格不会被两人同时持有",
          str({k: v for k, v in props.items() if v > 1}))

    # 破产后地产应转移，而不是凭空消失
    check(sum(len(p.props) for p in eng.players) <= 28,
          "地产总数不超过可购格数 28",
          str(sum(len(p.props) for p in eng.players)))


# --------------------------------------------------------------------- main
def main() -> None:
    cfg = settings.load()
    print("=" * 60)
    print("专注力大富翁 · 自检")
    print("=" * 60)

    test_board()
    test_scoring(cfg)
    test_overload(cfg)
    test_void(cfg)
    test_economy()
    test_full_game()

    print("\n" + "=" * 60)
    if _FAIL:
        print(f"失败 {len(_FAIL)}/{_TOTAL}：")
        for f in _FAIL:
            print("  -", f)
        sys.exit(1)
    print(f"全部通过（{_TOTAL} 项）")


if __name__ == "__main__":
    main()
