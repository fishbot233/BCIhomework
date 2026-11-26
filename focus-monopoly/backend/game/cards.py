"""卡牌：机会 12 张、命运 12 张。

数量较标准版（各 16 张）略作精简，去掉了 4 张纯文本叙事卡，效果类型不变。
"""

from __future__ import annotations

CHANCE = [
    {"id": "C1", "text": "银行支付股息", "effect": {"kind": "cash", "delta": 50}},
    {"id": "C2", "text": "前进到起点，领取薪水", "effect": {"kind": "move_to", "pos": 0, "collect_go": True}},
    {"id": "C3", "text": "前进到伊利诺伊大道", "effect": {"kind": "move_to", "pos": 24}},
    {"id": "C4", "text": "前进到圣查尔斯广场", "effect": {"kind": "move_to", "pos": 11}},
    {"id": "C5", "text": "前进到最近的公用事业", "effect": {"kind": "nearest", "target": "utility"}},
    {"id": "C6", "text": "前进到最近的铁路", "effect": {"kind": "nearest", "target": "railroad"}},
    {"id": "C7", "text": "建筑贷款到期", "effect": {"kind": "per_building", "house": 25, "hotel": 100}},
    {"id": "C8", "text": "出狱卡", "effect": {"kind": "jail_card"}},
    {"id": "C9", "text": "后退三格", "effect": {"kind": "back", "n": 3}},
    {"id": "C10", "text": "直接入狱", "effect": {"kind": "go_to_jail"}},
    {"id": "C11", "text": "支付学费", "effect": {"kind": "cash", "delta": -150}},
    {"id": "C12", "text": "董事会决议：每位玩家支付你 50", "effect": {"kind": "collect_each", "amount": 50}},
]

CHEST = [
    {"id": "F1", "text": "医疗费用", "effect": {"kind": "cash", "delta": -100}},
    {"id": "F2", "text": "出售股票获利", "effect": {"kind": "cash", "delta": 50}},
    {"id": "F3", "text": "出狱卡", "effect": {"kind": "jail_card"}},
    {"id": "F4", "text": "直接入狱", "effect": {"kind": "go_to_jail"}},
    {"id": "F5", "text": "人寿保险到期", "effect": {"kind": "cash", "delta": 100}},
    {"id": "F6", "text": "医院费用", "effect": {"kind": "cash", "delta": -100}},
    {"id": "F7", "text": "银行错误对账，收到 200", "effect": {"kind": "cash", "delta": 200}},
    {"id": "F8", "text": "支付医生诊费", "effect": {"kind": "cash", "delta": -50}},
    {"id": "F9", "text": "遗产继承", "effect": {"kind": "cash", "delta": 100}},
    {"id": "F10", "text": "房屋维修", "effect": {"kind": "per_building", "house": 25, "hotel": 100}},
    {"id": "F11", "text": "选美比赛二等奖", "effect": {"kind": "cash", "delta": 10}},
    {"id": "F12", "text": "缴纳罚款", "effect": {"kind": "cash", "delta": -15}},
]
