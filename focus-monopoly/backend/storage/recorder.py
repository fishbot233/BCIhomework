"""检定记录（SQLite）。

只有一个目的：把每一次检定落盘，事后能回答「这个玩家到底是哪一项拖后腿」。
棋局本身不需要数据库——棋盘状态在内存里就够了，所以默认关闭。

表结构刻意保持扁平，方便直接喂给 pandas：

    rolls(ts, round_no, turn_no, player, dice, p, q, d, s, r,
          duration, th_enter, th_exit, fatigue, overload, void_reason)

用法：
    from backend.storage.recorder import Recorder
    rec = Recorder("storage/focus-monopoly.db")
    rec.log_roll(...)
    rec.close()

    python -m backend.storage.recorder      # 打印汇总
"""

from __future__ import annotations

import os
import sqlite3
import time
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS rolls (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL    NOT NULL,
    round_no    INTEGER,
    turn_no     INTEGER,
    player      TEXT,
    dice        INTEGER,
    p           REAL,
    q           REAL,
    d           REAL,
    s           REAL,
    r           REAL,
    duration    REAL,
    th_enter    REAL,
    th_exit     REAL,
    fatigue     REAL,
    overload    INTEGER DEFAULT 0,
    void_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_rolls_player ON rolls(player);
"""


class Recorder:
    def __init__(self, path: str):
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------------
    def log_roll(self, *, player: str, dice: int, result: dict,
                 round_no: int = 0, turn_no: int = 0,
                 th_enter: float = 0.0, th_exit: float = 0.0,
                 fatigue: float = 0.0) -> None:
        self.conn.execute(
            "INSERT INTO rolls (ts, round_no, turn_no, player, dice, p, q, d, s, r,"
            " duration, th_enter, th_exit, fatigue, overload, void_reason)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                time.time(), round_no, turn_no, player, int(dice),
                result.get("p"), result.get("q"), result.get("d"),
                result.get("s"), result.get("r"), result.get("duration"),
                th_enter, th_exit, fatigue,
                1 if result.get("overload") else 0,
                result.get("reason"),
            ),
        )
        self.conn.commit()

    # ------------------------------------------------------------------
    def summary(self, player: Optional[str] = None) -> list[dict]:
        sql = ("SELECT player, COUNT(*) n, ROUND(AVG(p),3) p, ROUND(AVG(q),3) q,"
               " ROUND(AVG(d),3) d, ROUND(AVG(s),3) s, ROUND(AVG(r),3) r,"
               " ROUND(AVG(dice),2) dice FROM rolls")
        args: tuple = ()
        if player:
            sql += " WHERE player = ?"
            args = (player,)
        sql += " GROUP BY player ORDER BY n DESC"
        cur = self.conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:                          # noqa: BLE001
            pass


def main() -> None:
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "storage", "focus-monopoly.db")
    if not os.path.exists(path):
        print(f"还没有记录文件：{path}")
        print("在 config/default.json 里把 storage.enabled 设为 true 后跑一局即可生成。")
        return
    rec = Recorder(path)
    rows = rec.summary()
    if not rows:
        print("暂无记录。")
        rec.close()
        return
    print(f"{'玩家':<10}{'次数':>5}{'P':>7}{'Q':>7}{'D':>7}{'S':>7}{'R':>7}{'骰点':>7}")
    print("-" * 57)
    for r in rows:
        print(f"{r['player']:<10}{r['n']:>5}{r['p']:>7}{r['q']:>7}"
              f"{r['d']:>7}{r['s']:>7}{r['r']:>7}{r['dice']:>7}")
    rec.close()


if __name__ == "__main__":
    main()
