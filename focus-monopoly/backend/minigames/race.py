"""运动想象赛车。

玩法
----
俯视图上看三条车道，小车在最下方。屏幕提示「想象左手」或「想象右手」，
进入 2–4 秒的想象期；想象期结束时小车向左或向右移动一个车道，并给出
一次反馈。躲开从上方驶来的障碍，坚持 20 秒即胜利。失败无惩罚。

三轮状态机
----------
    prompt（0.9 s，显示提示方向）
        ↓
    imagery（2.0–4.0 s，等待想象 / 等待按键）
        ↓  想象期结束，判定是否达成
    result（0.45 s，显示 ✓ / ✗）
        ↓
    下一次 trial，直到 20 秒

障碍永远生成在「小车当前所在车道」，并且恰好在想象期结束后 0.25 秒抵达
车头。也就是说：**照提示做就不会撞**。这不是偷懒，而是把玩法收敛到「服从
指令」这一件事上——判据只有想象期内的调节量，若还让玩家自己选方向，就多
了一个游戏本身无法验证的自由度。

关于「运动想象」的诚实说明
--------------------------
本项目没有实现左右手运动想象的二分类（那需要 CSP + LDA 与 20 次以上的
标定试次）。当前实现用的是**代理判据**：想象期内是否达成持续调节量。
有设备时看 1 − 专注度/100（相对 α 功率的归一化形式）是否在窗口内维持
足够比例；无设备时看方向键是否按对。这是可复现的降级方案，不是解码。
"""

from __future__ import annotations

from .base import MiniGame

LANES = 3
GRACE_S = 0.25          # 障碍比想象期晚到 0.25 秒，给移动动画留时间
PROMPT_S = 0.9
RESULT_S = 0.45


class RaceGame(MiniGame):
    kind = "race"
    title = "运动想象赛车"

    def __init__(self, cfg: dict | None = None, seed=None):
        super().__init__(cfg, seed)
        self.lanes = int(self.cfg.get("lanes", LANES))
        self.prompt_s = float(self.cfg.get("prompt_s", PROMPT_S))
        self.result_s = float(self.cfg.get("result_s", RESULT_S))
        self.win_s = float(self.cfg.get("win_s", 20.0))
        self.duration = self.win_s
        self.reward_win = int(self.cfg.get("reward", 300))

        # 想象期时长区间（需求：2–4 秒）
        w = self.cfg.get("imagery_s", [2.0, 4.0])
        self.w_min, self.w_max = float(w[0]), float(w[1])

        # 代理判据参数：阈值与所需占比
        self.effort_th = float(self.cfg.get("effort_th", 0.50))
        self.effort_need = float(self.cfg.get("effort_need", 0.55))

        self.lane = 1
        self.phase = "prompt"
        self.phase_left = self.prompt_s
        self.prompt_dir = 1
        self.target_lane = 1
        self.imagery_total = 0.0
        self.imagery_left = 0.0
        self.effort = 0.0
        self.key_dir = 0
        self.key_dir_ok = False
        self.feedback = ""
        self.obstacles: list[dict] = []
        self._oid = 0
        self.hits = 0
        self.crash = False
        self._started = False

    # ------------------------------------------------------------------ 生命周期
    def start(self, source: str = "keys") -> None:
        super().start(source)
        self.lane = 1
        self.phase = "prompt"
        self.feedback = ""
        self.obstacles = []
        self.trials = 0
        self.hits = 0
        self.crash = False
        self._begin_prompt()

    def _begin_prompt(self) -> None:
        self.trials += 1
        self.prompt_dir = self._choose_dir()
        self.target_lane = max(0, min(self.lanes - 1, self.lane + self.prompt_dir))
        self.phase = "prompt"
        self.phase_left = self.prompt_s
        self.feedback = ""

    def _choose_dir(self) -> int:
        if self.lane <= 0:
            return 1
        if self.lane >= self.lanes - 1:
            return -1
        return self.rng.choice([-1, 1])

    # ------------------------------------------------------------------ 推进
    def tick(self, dt: float, obs: dict) -> None:
        if self.finished:
            return
        dt = max(0.0, min(0.1, dt))
        self.source = obs.get("source", self.source)
        self.t += dt
        self._move_obstacles(dt)
        if self.finished:
            return

        self.phase_left -= dt

        if self.phase == "prompt":
            if self.phase_left <= 0:
                self._begin_imagery()

        elif self.phase == "imagery":
            self.imagery_left -= dt
            if self.source == "eeg":
                pull = 1.0 - float(obs.get("a", 50.0)) / 100.0
                if pull >= self.effort_th:
                    self.effort += dt
            else:
                if self.key_dir_ok:
                    self.effort += dt          # 已按对方向，视为整段有效
            if self.imagery_left <= 0:
                self._end_imagery()

        elif self.phase == "result":
            if self.phase_left <= 0:
                self._begin_prompt()

        if self.t >= self.win_s and not self.finished:
            self._finish(True, self.reward_win, f"坚持 {self.win_s:.0f} 秒，挑战成功")

    def _begin_imagery(self) -> None:
        span = max(0.1, self.w_max - self.w_min)
        self.imagery_total = self.w_min + self.rng.random() * span
        self.imagery_left = self.imagery_total
        self.effort = 0.0
        self.key_dir = 0
        self.key_dir_ok = False
        self.phase = "imagery"

        # 必躲的障碍：生成在当前车道，恰好在想象期结束 + GRACE 秒后到达车头
        self._spawn(self.lane, self.imagery_total + GRACE_S)
        # 装饰障碍：既不在当前车道、也不在目标车道，纯视觉，永远不会撞到
        free = [i for i in range(self.lanes)
                if i != self.lane and i != self.target_lane]
        if free:
            self._spawn(self.rng.choice(free), self.imagery_total + GRACE_S + 1.1,
                        harmless=True)

    def _spawn(self, lane: int, dur: float, harmless: bool = False) -> None:
        self._oid += 1
        self.obstacles.append({"id": self._oid, "lane": int(lane), "y": 0.0,
                               "dur": max(0.4, float(dur)), "hit": False,
                               "harmless": bool(harmless)})

    def _move_obstacles(self, dt: float) -> None:
        alive = []
        for o in self.obstacles:
            o["y"] += dt / o["dur"]
            if o["y"] >= 1.0 and not o["hit"]:
                o["hit"] = True
                if o["lane"] == self.lane and not o.get("harmless"):
                    self.crash = True
                    self._finish(False, 0, "撞上障碍，挑战失败（无惩罚）")
                    return
            if o["y"] <= 1.2:
                alive.append(o)
        self.obstacles = alive

    def _end_imagery(self) -> None:
        if self.source == "eeg":
            ratio = self.effort / max(1e-6, self.imagery_total)
            ok = ratio >= self.effort_need
        else:
            ok = self.key_dir_ok

        if ok:
            self.lane = self.target_lane
            self.hits += 1
            self.feedback = "ok"
        else:
            self.feedback = "miss"

        self.phase = "result"
        self.phase_left = self.result_s

    # ------------------------------------------------------------------ 指令
    def command(self, cmd: dict) -> None:
        if self.finished or cmd.get("type") != "lane":
            return
        d = int(cmd.get("dir", 0))
        if d not in (-1, 1):
            return
        self.key_dir = d
        # 提示阶段就允许输入：提示写得很直白（「想象左手」），要求玩家
        # 等到想象期再按只是多考一次手速，对玩法没有增益。
        if self.phase in ("prompt", "imagery") and d == self.prompt_dir:
            self.key_dir_ok = True

    # ------------------------------------------------------------------ 快照
    def to_dict(self) -> dict:
        d = super().to_dict()
        d.update({
            "lanes": self.lanes,
            "lane": self.lane,
            "phase": self.phase,
            "promptDir": self.prompt_dir if self.phase in ("prompt", "imagery") else 0,
            "phaseLeft": round(max(0.0, self.phase_left), 2),
            "imageryLeft": round(max(0.0, self.imagery_left), 2),
            "imageryTotal": round(self.imagery_total, 2),
            "effort": round(self.effort / self.imagery_total, 2) if self.imagery_total else 0.0,
            "feedback": self.feedback,
            "trials": self.trials,
            "hits": self.hits,
            "crash": self.crash,
            "obstacles": [{"id": o["id"], "lane": o["lane"], "y": round(o["y"], 3)}
                          for o in self.obstacles],
        })
        return d
