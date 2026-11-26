"""标准 40 格棋盘数据。

名称、价格、租金、建房费均与标准大富翁一致，不做题材化改写。
租金序列含义：空地 / 1 房 / 2 房 / 3 房 / 4 房 / 酒店。
"""

from __future__ import annotations

from dataclasses import dataclass, field

GROUPS = {
    "brown": "棕",
    "lightblue": "浅蓝",
    "pink": "粉",
    "orange": "橙",
    "red": "红",
    "yellow": "黄",
    "green": "绿",
    "darkblue": "深蓝",
}

# 每组的建房成本
HOUSE_COST = {
    "brown": 50, "lightblue": 50, "pink": 100, "orange": 100,
    "red": 150, "yellow": 150, "green": 200, "darkblue": 200,
}

START_CASH = 1500
GO_SALARY = 200
JAIL_POS = 10
GO_TO_JAIL_POS = 30


@dataclass
class Square:
    idx: int
    name: str
    kind: str                      # go/property/railroad/utility/chance/chest/tax/jail/free/gotojail
    group: str = ""
    price: int = 0
    rents: list[int] = field(default_factory=list)
    tax: int = 0

    @property
    def house_cost(self) -> int:
        return HOUSE_COST.get(self.group, 0)


def _p(idx, name, group, price, rents):
    return Square(idx, name, "property", group, price, rents)


BOARD: list[Square] = [
    Square(0, "起点", "go"),
    _p(1, "地中海大道", "brown", 60, [2, 10, 30, 90, 160, 250]),
    Square(2, "命运", "chest"),
    _p(3, "波罗的海大道", "brown", 60, [4, 20, 60, 180, 320, 450]),
    Square(4, "所得税", "tax", tax=200),
    Square(5, "雷丁铁路", "railroad", price=200),
    _p(6, "东方大道", "lightblue", 100, [6, 30, 90, 270, 400, 550]),
    Square(7, "机会", "chance"),
    _p(8, "佛蒙特大道", "lightblue", 100, [6, 30, 90, 270, 400, 550]),
    _p(9, "康涅狄格大道", "lightblue", 120, [8, 40, 100, 300, 450, 600]),
    Square(10, "监狱／探监", "jail"),
    _p(11, "圣查尔斯广场", "pink", 140, [10, 50, 150, 450, 625, 750]),
    Square(12, "电力公司", "utility", price=150),
    _p(13, "州立大道", "pink", 140, [10, 50, 150, 450, 625, 750]),
    _p(14, "弗吉尼亚大道", "pink", 160, [12, 60, 180, 500, 700, 900]),
    Square(15, "宾夕法尼亚铁路", "railroad", price=200),
    _p(16, "圣詹姆斯广场", "orange", 180, [14, 70, 200, 550, 750, 950]),
    Square(17, "命运", "chest"),
    _p(18, "田纳西大道", "orange", 180, [14, 70, 200, 550, 750, 950]),
    _p(19, "纽约大道", "orange", 200, [16, 80, 220, 600, 800, 1000]),
    Square(20, "免费停车", "free"),
    _p(21, "肯塔基大道", "red", 220, [18, 90, 250, 700, 875, 1050]),
    Square(22, "机会", "chance"),
    _p(23, "印第安纳大道", "red", 220, [18, 90, 250, 700, 875, 1050]),
    _p(24, "伊利诺伊大道", "red", 240, [20, 100, 300, 750, 925, 1100]),
    Square(25, "B&O 铁路", "railroad", price=200),
    _p(26, "大西洋大道", "yellow", 260, [22, 110, 330, 800, 975, 1150]),
    _p(27, "文特诺大道", "yellow", 260, [22, 110, 330, 800, 975, 1150]),
    Square(28, "自来水厂", "utility", price=150),
    _p(29, "马文花园", "yellow", 280, [24, 120, 360, 850, 1025, 1200]),
    Square(30, "入狱", "gotojail"),
    _p(31, "太平洋大道", "green", 300, [26, 130, 390, 900, 1100, 1275]),
    _p(32, "北卡罗来纳大道", "green", 300, [26, 130, 390, 900, 1100, 1275]),
    Square(33, "命运", "chest"),
    _p(34, "宾夕法尼亚大道", "green", 320, [28, 150, 450, 1000, 1200, 1400]),
    Square(35, "短线铁路", "railroad", price=200),
    Square(36, "机会", "chance"),
    _p(37, "公园广场", "darkblue", 350, [35, 175, 500, 1100, 1300, 1500]),
    Square(38, "奢侈税", "tax", tax=100),
    _p(39, "木板路", "darkblue", 400, [50, 200, 600, 1400, 1700, 2000]),
]

assert len(BOARD) == 40

PROPERTY_IDS = [s.idx for s in BOARD if s.kind == "property"]
RAILROAD_IDS = [s.idx for s in BOARD if s.kind == "railroad"]
UTILITY_IDS = [s.idx for s in BOARD if s.kind == "utility"]


def by_group(group: str) -> list[int]:
    return [s.idx for s in BOARD if s.group == group]


def board_payload() -> list[dict]:
    out = []
    for s in BOARD:
        out.append({
            "idx": s.idx,
            "name": s.name,
            "kind": s.kind,
            "group": s.group,
            "groupName": GROUPS.get(s.group, ""),
            "price": s.price,
            "rents": s.rents,
            "houseCost": s.house_cost,
            "tax": s.tax,
        })
    return out
