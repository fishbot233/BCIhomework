"""专注力大富翁 —— 服务端（仅标准库）。

架构位置对应设计文档 3.2 节。本文件是「服务端」这一层的全部实现：

    采集适配器 ──▶ FSM ──▶ 计分 ──▶ 回合引擎
         │                             │
         └────────── 快照 ──SSE────────┘──▶ 浏览器

三条工程约束
------------
1. 棋盘的唯一权威在服务端。骰点由脑机判定产生，如果判定放在前端，
   打开控制台改个变量就能一直掷 6。
2. 所有状态变更只在 tick 线程里发生。HTTP 线程只往命令队列投递，
   不做任何直接修改——否则一次点击就可能和状态机推进交错。
3. 零第三方依赖。只有 raw 设备路径（BDF / 真实放大器）需要 numpy，
   index 设备路径（模拟器）纯标准库即可跑。

对外接口
--------
    GET  /                    前端页面
    GET  /api/board           静态棋盘数据（只在载入时取一次）
    GET  /api/state           一次性快照
    GET  /api/events          SSE 快照流
    POST /api/hold            空格按下 / 松开
    POST /api/mg              小游戏输入（方向键 / 空格）
    POST /api/abort           主动放弃本次检定
    POST /api/action          买入 / 升级 / 变卖 / 接受小游戏 / 结束回合
    POST /api/start           开局（带所选回合数）
    GET  /api/log             完整对局记录（事件栏旁边的「全部记录」用）
    POST /api/calibrate       开始 / 取消校准
    POST /api/poor_contact    模拟电极接触不良
    POST /api/reset           重开一局
"""

from __future__ import annotations

import json
import math
import os
import queue
import threading
import time
import traceback
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from . import minigames, settings
from .acquisition.base import AttentionProvider, DeviceError
from .acquisition.simulator import SpaceHoldSimulator
from .bci.calibrate import Calibrator, Stage
from .bci.fatigue import Fatigue
from .bci.fsm import Phase as FsmPhase
from .bci.fsm import RollFSM
from .game.board import board_payload
from .game.engine import PHASE_PLAYING, GameEngine

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND = os.path.join(ROOT, "frontend")
BOARD_PAYLOAD = board_payload()

CURVE_WINDOW_S = 15.0


def _clean(d: dict) -> dict:
    """剥掉配置里的说明字段，只留可用参数。"""
    return {k: v for k, v in d.items() if not k.startswith("_")}


class Session:
    """一局游戏 + 一条信号链路的运行态。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.cmds: queue.Queue = queue.Queue()
        self.snapshot: dict = {}
        self.version = 0
        self.running = True

        self.tick_hz = int(cfg["server"].get("tick_hz", 20))
        self.sse_hz = int(cfg["server"].get("sse_hz", 10))
        self.ai_delay = float(cfg["game"].get("ai_delay_s", 0.9))
        # 事件栏一条停留多久。AI 的节奏按它配速，两边必须是同一个数，
        # 否则前端还没播完、后端已经跑到下一个玩家了。
        self.event_hold = float(cfg["game"].get("event_hold_s", 1.0))
        # 上一局选的回合数：重开时作为默认值带回开局弹窗
        self.max_rounds_pref = int(cfg["game"].get("max_rounds", 10))

        self.fatigue = Fatigue(**_clean(cfg["fatigue"]))
        self.base_enter = float(cfg["thresholds"]["default_enter"])
        self.base_exit = float(cfg["thresholds"]["default_exit"])
        self.fsm = RollFSM(cfg, self.base_enter, self.base_exit)

        ccal = cfg["calibration"]
        self.calib_cfg = ccal
        self.calibrator = Calibrator(
            rest_s=float(ccal["rest_s"]),
            focus_s=float(ccal["focus_s"]),
            skip_head_s=float(ccal["skip_head_s"]),
        )
        self._calib_applied = True

        self.provider, self.device_name, self.device_warning = self._make_device(cfg)
        self.adapter = self.provider.adapter

        self.a = 35.0
        self.sqi = 96.0
        self.ei = float("nan")
        self._stuck_t0 = None
        self._stuck_warned = False
        # 「开始掷骰」是一次显式的武装动作：点之前状态机不动，点之后才开始记录。
        # 这样计量条的出现时机由玩家决定（设计 2.2 / 5.2），而不是「一越线就开打」。
        self.armed = False
        self.armed_t0 = 0.0
        self.t_idle = float(cfg["fsm"].get("t_idle_s", 8.0))
        self.curve: deque = deque(maxlen=1600)
        self.events: deque = deque(maxlen=24)
        self._seq = 0
        self.last_result: Optional[dict] = None
        self.ai_timer = 0.0
        # AI 出下一步之前要等的秒数：每次动作产生几条事件就等几个 event_hold，
        # 让服务端的出招节奏和前端「一条停一秒」的播报节奏对齐（见 _pump_ai）
        self.ai_wait = self.ai_delay
        self.started = time.monotonic()
        self._t_prev = time.monotonic()

        # 小游戏：引擎只负责「什么时候开始 / 什么时候结算」，玩法本身
        # 由 backend/minigames 里的对象驱动，两边通过 phase 交接。
        self.mg_cfg = _clean(cfg.get("minigame", {}) or {})
        self.minigame: Optional[minigames.MiniGame] = None
        self.mg_source = "eeg" if getattr(self.provider.adapter, "kind", "index") == "raw" else "keys"

        self.engine = self._new_engine()

        self.recorder = None
        st = cfg.get("storage", {})
        if st.get("enabled"):
            try:
                from .storage.recorder import Recorder
                path = st.get("path", "storage/focus-monopoly.db")
                if not os.path.isabs(path):
                    path = os.path.join(ROOT, path)
                self.recorder = Recorder(path)
            except Exception:                 # noqa: BLE001
                traceback.print_exc()

        if ccal.get("enabled"):
            self.calibrator.start()
            self._calib_applied = False

        if self.device_warning:
            self.toast(self.device_warning, "warn")
        if getattr(self.adapter, "kind", "index") == "raw":
            self.toast(f"数据源：{self.device_name}（专注度由脑电实时计算，无需按键）", "info")
        else:
            self.toast(f"数据源：{self.device_name}（按住空格蓄力，达到阈值开始检定）", "info")

    # ------------------------------------------------------------------ 装配
    def _new_engine(self) -> GameEngine:
        g = _clean(self.cfg["game"])
        g["max_rounds"] = int(self.max_rounds_pref)
        g["minigame"] = {"reward": int(self.mg_cfg.get("reward", 300))}
        return GameEngine(g, seed=None,
                          n_ai=int(g.get("n_ai", 2)),
                          difficulty=g.get("difficulty", "normal"))

    def _mg_config(self, kind: str) -> dict:
        """取某个小游戏的参数：顶层 reward 兜底，kind 子表覆盖。"""
        base = dict(self.mg_cfg)
        sub = dict(base.pop(kind, {}) or {})
        sub.setdefault("reward", int(base.get("reward", 300)))
        return sub

    def _make_device(self, cfg: dict):
        dev = cfg["device"]
        mode = str(dev.get("mode", "simulator")).lower()
        warn = ""

        if mode == "bdf":
            try:
                from .acquisition.bdf_replay import BdfReplayAdapter
                from .processing.processor import SignalProcessor
                path = dev.get("bdf_path")
                if not path or not os.path.exists(path):
                    raise DeviceError(f"BDF 文件不存在：{path}")
                adapter = BdfReplayAdapter(path, speed=float(dev.get("bdf_speed", 1.0)))
                proc_cfg = {"primary_channels": ["F3", "F4"]}
                proc_cfg.update(_clean(cfg["processing"]))
                provider = AttentionProvider(adapter, SignalProcessor(proc_cfg))
                provider.open()                            # 打开文件并挂上回放时钟
                return provider, adapter.name, warn
            except Exception as exc:                      # noqa: BLE001
                warn = f"BDF 回放不可用（{exc}），已回退到模拟源"
                mode = "simulator"

        if mode == "hid":
            try:
                from .acquisition.hid_device import JLEegHidAdapter
                from .processing.processor import SignalProcessor

                def _hex(v):
                    if v is None or v == "":
                        return None
                    return int(v, 0) if isinstance(v, str) else int(v)

                adapter = JLEegHidAdapter(vid=_hex(dev.get("hid_vid")),
                                          pid=_hex(dev.get("hid_pid")))
                proc_cfg = {"primary_channels": ["F3", "F4"]}
                proc_cfg.update(_clean(cfg["processing"]))
                provider = AttentionProvider(adapter, SignalProcessor(proc_cfg))
                provider.open()                            # 枚举失败在这里抛
                return provider, adapter.name, warn
            except Exception as exc:                      # noqa: BLE001
                warn = f"真实设备未接通（{exc}），已回退到模拟源"
                mode = "simulator"

        adapter = SpaceHoldSimulator(seed=cfg["device"].get("simulator_seed"), cfg=cfg)
        provider = AttentionProvider(adapter)
        provider.open()
        return provider, adapter.name, warn

    # ------------------------------------------------------------------ 事件
    def toast(self, text: str, kind: str = "info") -> None:
        self._seq += 1
        self.events.append({"seq": self._seq, "text": text, "kind": kind,
                            "t": round(time.monotonic() - self.started, 1)})

    # ------------------------------------------------------------------ 主循环
    def run(self) -> None:
        period = 1.0 / max(1, self.tick_hz)
        nxt = time.monotonic()
        while self.running:
            now = time.monotonic()
            if now < nxt:
                time.sleep(min(0.008, nxt - now))
                continue
            nxt += period
            if nxt < now - period:
                nxt = now + period            # 落后太多就重新对齐，不追帧
            try:
                self.tick()
            except Exception:                 # noqa: BLE001
                traceback.print_exc()

    def stop(self) -> None:
        self.running = False
        try:
            self.provider.close()
        except Exception:                     # noqa: BLE001
            pass

    def tick(self) -> None:
        now = time.monotonic()
        dt = min(0.25, max(0.0, now - self._t_prev))
        self._t_prev = now

        with self.lock:
            self._drain_commands()
            sample = self.provider.poll()
            if sample is not None:
                self._on_sample(sample, dt)
            self._pump_minigame(dt)
            self._pump_ai(dt)
            self._publish(now)

    # ------------------------------------------------------------------ 采样
    def _on_sample(self, s, dt: float) -> None:
        self.a = float(s.a)
        self.sqi = float(s.sqi)
        self.ei = float(getattr(s, "ei", float("nan")))
        self.curve.append((s.t, self.a))

        self._watch_anchor_stuck()

        if self.calibrator.stage in (Stage.REST, Stage.FOCUS):
            self.calibrator.tick(dt)
            self.calibrator.add(self.a)
            if self.calibrator.stage == Stage.DONE and not self._calib_applied:
                self._apply_calibration()
            return

        if not self._fsm_active():
            if self.fsm.phase != FsmPhase.IDLE:
                self.fsm.reset()
            self.armed = False
            return

        # 武装之前不推进状态机：玩家可能还在读界面
        if not self.armed:
            if self.fsm.phase != FsmPhase.IDLE:
                self.fsm.reset()
            return

        # 兜底：点了「开始掷骰」却一直不起伏，说明玩家没在配合（或在发呆骗超时）。
        # 8 秒后自动收摊，本次不消耗回合。用墙钟计时，理由同 _watch_anchor_stuck。
        if (self.fsm.phase == FsmPhase.IDLE
                and time.monotonic() - self.armed_t0 > self.t_idle):
            self.armed = False
            self.fsm.reset()
            fn = getattr(self.adapter, "set_holding", None)
            if callable(fn):
                fn(False)
            self.toast(f"{self.t_idle:.0f} 秒内未越过 θ进，本次掷骰未开始（不消耗回合）", "warn")
            return

        th_e, th_x = self.fatigue.apply(self.base_enter, self.base_exit)
        self.fsm.set_thresholds(th_e, th_x)

        if self.fsm.phase == FsmPhase.ROLLING and s.sqi >= self.fsm.sqi_min:
            q = max(0.0, min(1.0, (self.a - th_x) / max(1e-6, 100.0 - th_x)))
            self.fatigue.add_focus(dt, q)

        self._apply_events(self.fsm.update(s.t, self.a, s.sqi))

    def _watch_anchor_stuck(self) -> None:
        """raw 设备下专注度长期贴 0 或 100，几乎一定是 EI 锚点没标定。

        这时玩家看到的是"游戏坏了"，而真正的原因藏在配置里两个数字上。
        与其让人对着不动的进度条猜，不如直接说出来，并给出该填什么。

        计时用墙钟而不是累加 tick 的 dt：处理层每 0.25 s 才产出一个样本，
        按 dt 累加会把 10 秒拖成 50 秒；也不能用样本时间戳——BDF 快放时
        样本时间跑得比墙钟快。
        """
        if getattr(self.adapter, "kind", "index") != "raw":
            return
        a = self.a
        if not (a <= 1.0 or a >= 99.0):
            self._stuck_t0 = None
            return
        now = time.monotonic()
        if self._stuck_t0 is None:
            self._stuck_t0 = now
            return
        if now - self._stuck_t0 < 10.0 or self._stuck_warned:
            return
        self._stuck_warned = True
        edge = "0" if a <= 1.0 else "100"
        ei_txt = "—" if not math.isfinite(self.ei) else f"{self.ei:+.2f}"
        hint = "ei_rest 偏高" if a <= 1.0 else "ei_focus 偏低"
        self.toast(
            f"专注度连续 10 秒贴在 {edge} 分（原始 EI≈{ei_txt}），{hint}——"
            f"请用 python -m backend.tools.probe_bdf --rest 60 量出锚点，"
            f"写进 backend/config/local.json 的 processing.ei_rest / ei_focus",
            "warn",
        )

    def _fsm_active(self) -> bool:
        g = self.engine
        if g.winner is not None:
            return False
        if g.phase != "AWAIT_ROLL":
            return False
        return not g.current.is_ai

    def _apply_calibration(self) -> None:
        r = self.calibrator.result or {}
        self.base_enter = float(r.get("th_enter", self.base_enter))
        self.base_exit = float(r.get("th_exit", self.base_exit))
        self._calib_applied = True
        self.fsm.reset()
        q = "宽容模式（调节幅度偏小）" if r.get("quality") == "lenient" else "校准通过"
        self.toast(f"校准完成，{q}：θ_enter={self.base_enter:.0f}，θ_exit={self.base_exit:.0f}", "ok")

    # ------------------------------------------------------------------ 武装
    def _arm(self) -> None:
        """点「开始掷骰」：进入记录状态。"""
        if not self._fsm_active() or self.armed:
            return
        self.armed = True
        self.armed_t0 = time.monotonic()
        self.fsm.reset()
        raw = getattr(self.adapter, "kind", "index") == "raw"
        fn = getattr(self.adapter, "set_holding", None)
        if callable(fn) and not raw:
            fn(True)          # 键盘/模拟源：点按钮等价于按住不放
            self.toast("开始记录：按住不放，越久骰点越高；点「落骰」结束", "ok")
        else:
            self.toast("开始记录：把专注度推到 θ进 以上并保持", "ok")

    def _disarm(self) -> None:
        """点「落骰」：松开保持，让状态机自然结算。

        注意这里**不能**调 abort——abort 会把骰点直接记成 1，而「落骰」
        在语义上等于键盘路径的"松开按键"：专注度掉下去、跌破 θ出、驻留
        0.6 秒后按四分量正常结算。鼠标玩家和键盘玩家必须拿到同一套判定，
        否则只用鼠标的人永远掷出 1 点。
        """
        if not self.armed:
            return
        fn = getattr(self.adapter, "set_holding", None)
        if callable(fn):
            fn(False)
        if self.fsm.phase == FsmPhase.ROLLING:
            return                      # 等 a 跌破 θ出 后由 _on_roll 收尾
        self.armed = False
        self.fsm.reset()
        self.toast("已取消本次掷骰（不消耗回合）", "warn")

    def _abort(self) -> None:
        """点「放弃」/ 按 Esc：明确放弃，骰点记 1。"""
        if not self.armed:
            return
        fn = getattr(self.adapter, "set_holding", None)
        if callable(fn):
            fn(False)
        if self.fsm.phase == FsmPhase.ROLLING:
            self._apply_events(self.fsm.abort(time.monotonic()))
        else:
            self.armed = False
            self.fsm.reset()
            self.toast("已取消本次掷骰（不消耗回合）", "warn")

    # ------------------------------------------------------------------ 状态机事件
    def _apply_events(self, events: list[dict]) -> None:
        for ev in events:
            ty = ev.get("type")
            if ty == "roll_start":
                self.toast("检定开始：保持住", "ok")
            elif ty == "roll_warning":
                left = max(0.0, self.fsm.t_max - ev["elapsed"])
                self.toast(f"已保持 {ev['elapsed']:.1f} 秒，再过 {left:.1f} 秒将强制落骰并封顶 5 点", "warn")
            elif ty == "roll_void":
                self.toast(f"信号质量不足（有效率 {ev['valid_ratio']:.0%}），本次检定作废，不消耗回合", "warn")
            elif ty == "roll_result":
                self._on_roll(ev)

    def _on_roll(self, ev: dict) -> None:
        self.last_result = ev
        self.armed = False
        reason = ev.get("reason")

        if reason in ("too_short", "no_valid_sample"):
            self.toast("专注保持不足 3 秒，未形成有效检定（不消耗回合）", "warn")
            return
        if not ev.get("ok") and reason != "aborted":
            return

        dice = int(ev.get("dice", 1))
        if ev.get("overload"):
            self.toast(f"超过 {self.fsm.t_max:.0f} 秒上限，骰点封顶为 {dice}", "warn")
        if reason == "aborted":
            self.toast("已放弃本次检定，骰点记 1", "warn")

        detail = {
            "source": "bci",
            "p": ev.get("p", 0.0), "q": ev.get("q", 0.0), "d": ev.get("d", 0.0),
            "s": ev.get("s", 0.0), "r": ev.get("r", 0.0),
            "duration": ev.get("duration", 0.0),
            "label": (ev.get("diagnosis") or {}).get("label", ""),
            "th_enter": ev.get("th_enter"), "th_exit": ev.get("th_exit"),
        }
        self.engine.apply_roll(dice, detail)

        if self.recorder is not None:
            try:
                self.recorder.log_roll(
                    player=self.engine.current.name, dice=dice, result=ev,
                    round_no=self.engine.round, turn_no=self.engine.turn_no,
                    th_enter=self.fsm.th_enter, th_exit=self.fsm.th_exit,
                    fatigue=self.fatigue.level,
                )
            except Exception:                 # noqa: BLE001
                traceback.print_exc()

    # ------------------------------------------------------------------ 小游戏
    def _pump_minigame(self, dt: float) -> None:
        """把 tick 的心跳转给小游戏。

        小游戏自己不知道脑机是什么：它只拿到 source 和一个已经归一化好的
        观测。设备路径给 `a`（0–100），键盘路径给 `hold`。这条边界让两个
        玩法在没有放大器时也能完整跑通。
        """
        g = self.engine
        if g.phase != PHASE_PLAYING:
            return
        mg = self.minigame
        if mg is None:
            g.finish_minigame(False, 0, "小游戏未初始化")
            return
        if mg.finished:
            g.finish_minigame(mg.won, mg.reward, mg.message)
            kind = "ok" if mg.won else "info"
            self.toast(mg.message or ("小游戏成功" if mg.won else "小游戏失败"), kind)
            return

        obs = {
            "source": self.mg_source,
            "a": self.a,
            "sqi": self.sqi,
            "hold": bool(getattr(self.adapter, "holding", False)),
            "a_ref": float(self.fsm.th_enter if self.fsm.th_enter else self.base_enter),
        }
        try:
            mg.tick(dt, obs)
        except Exception:                     # noqa: BLE001
            traceback.print_exc()
            g.finish_minigame(False, 0, "小游戏异常结束")

    def _start_minigame(self, kind: str) -> None:
        try:
            cfg = self._mg_config(kind)
            seed = int(time.monotonic() * 1000) & 0x7FFFFFFF
            self.minigame = minigames.make(kind, cfg, seed=seed)
            self.minigame.start(self.mg_source)
        except Exception:                     # noqa: BLE001
            traceback.print_exc()
            self.minigame = None
            self.engine.finish_minigame(False, 0, "小游戏启动失败")

    # ------------------------------------------------------------------ AI
    def _pump_ai(self, dt: float) -> None:
        g = self.engine
        if g.winner is not None or not g.is_ai_turn():
            self.ai_timer = 0.0
            self.ai_wait = self.ai_delay
            return
        self.ai_timer += dt
        if self.ai_timer < self.ai_wait:
            return
        self.ai_timer = 0.0

        before = g.log_seq
        act = g.ai_act()
        if act == "end":
            self._after_end_turn()

        # 这一步吐出几条事件，就等几个「一秒」再走下一步。
        # AI 一步常常连抛三条（掷出 → 移动 → 到达），若只按 ai_delay 走，
        # 事件栏会积压成流水账、玩家一个也读不完；按事件数配速之后，
        # 每条事件都能独占整秒——这也是设计说明书里"事件逐个滚动出现"的实现。
        fresh = max(0, g.log_seq - before)
        self.ai_wait = max(self.ai_delay, fresh * self.event_hold)

    def _after_end_turn(self) -> None:
        rest = self.engine.take_rest()
        if rest:
            before = self.fatigue.level
            self.fatigue.rest(rest)
            if before - self.fatigue.level >= 1:
                self.toast(f"本回合休息，疲劳 −{before - self.fatigue.level:.0f}", "ok")

    # ------------------------------------------------------------------ 指令
    def _drain_commands(self) -> None:
        for _ in range(32):
            try:
                cmd = self.cmds.get_nowait()
            except queue.Empty:
                return
            try:
                self._handle(cmd)
            except Exception:                 # noqa: BLE001
                traceback.print_exc()

    def _handle(self, cmd: dict) -> None:
        op = cmd.get("op")

        if op == "hold":
            fn = getattr(self.adapter, "set_holding", None)
            if callable(fn):
                fn(bool(cmd.get("holding")))

        elif op == "mg":
            mg = self.minigame
            if mg is not None and not mg.finished:
                mg.command(dict(cmd.get("cmd") or {}))

        elif op == "arm":
            self._arm()

        elif op == "disarm":
            self._disarm()

        elif op == "abort":
            self._abort()

        elif op == "poor_contact":
            fn = getattr(self.adapter, "inject_poor_contact", None)
            if callable(fn):
                fn(float(cmd.get("seconds", 2.0)))
                self.toast("已注入 2 秒电极接触不良", "warn")
            else:
                self.toast("当前数据源不支持接触不良注入", "warn")

        elif op == "calibrate":
            if cmd.get("action") == "start":
                self.calibrator.start()
                self._calib_applied = False
                self.fsm.reset()
                self.toast("校准开始：先静息 8 秒（不要按空格），再专注 10 秒", "ok")
            else:
                self.calibrator = Calibrator(
                    rest_s=float(self.calib_cfg["rest_s"]),
                    focus_s=float(self.calib_cfg["focus_s"]),
                    skip_head_s=float(self.calib_cfg["skip_head_s"]),
                )
                self._calib_applied = True
                self.fsm.reset()
                self.toast("已取消校准，沿用当前阈值", "info")

        elif op == "action":
            self._game_action(cmd)

        elif op == "start_game":
            self._start_game(cmd.get("rounds"))

        elif op == "reset":
            self._reset()

    def _start_game(self, rounds) -> None:
        """开局：确定回合数并离开 SETUP。回合数由玩家手输，10–99。"""
        try:
            n = int(rounds) if rounds else self.max_rounds_pref
        except (TypeError, ValueError):
            n = self.max_rounds_pref
        n = max(10, min(99, n))
        if not self.engine.start_game(n):
            return                    # 已经在进行中，忽略重复点击
        self.max_rounds_pref = n
        self.minigame = None
        self.armed = False
        self.fsm.reset()
        self.ai_timer = 0.0
        self.ai_wait = self.ai_delay
        self.toast(f"第 1/{n} 回合，你先手——点「开始掷骰」", "ok")

    def _game_action(self, cmd: dict) -> None:
        g = self.engine
        if g.winner is not None or g.current.is_ai:
            return
        a = cmd.get("type")
        if a == "buy":
            g.buy()
        elif a == "decline":
            g.decline()
        elif a == "upgrade":
            g.upgrade()
        elif a == "skip_upgrade":
            g.skip_upgrade()
        elif a == "minigame_accept":
            kind = g.accept_minigame()
            if kind:
                self._start_minigame(kind)
        elif a == "minigame_decline":
            g.decline_minigame()
        elif a == "sell":
            g.sell(int(cmd.get("idx", -1)))
        elif a == "end_sell":
            g.end_sell()
        elif a == "end_turn":
            g.end_turn()
            self._after_end_turn()

    def _reset(self) -> None:
        self.engine = self._new_engine()
        self.minigame = None
        self.armed = False
        self.fatigue = Fatigue(**_clean(self.cfg["fatigue"]))
        self.base_enter = float(self.cfg["thresholds"]["default_enter"])
        self.base_exit = float(self.cfg["thresholds"]["default_exit"])
        self.fsm = RollFSM(self.cfg, self.base_enter, self.base_exit)
        self.calibrator = Calibrator(
            rest_s=float(self.calib_cfg["rest_s"]),
            focus_s=float(self.calib_cfg["focus_s"]),
            skip_head_s=float(self.calib_cfg["skip_head_s"]),
        )
        self._calib_applied = True
        self.last_result = None
        self.curve.clear()
        self.ai_timer = 0.0
        self.ai_wait = self.ai_delay
        fn = getattr(self.adapter, "reset", None)
        if callable(fn):
            fn()
        self.toast("新的一局：选好回合数就可以开始", "info")

    # ------------------------------------------------------------------ 快照
    def _publish(self, now: float) -> None:
        g = self.engine.snapshot()
        g.pop("board", None)

        curve = [[round(t - now, 2), round(a, 1)]
                 for t, a in self.curve if t >= now - CURVE_WINDOW_S]

        self.snapshot = {
            "version": self.version,
            "ts": round(now - self.started, 2),
            "device": {"name": self.device_name, "kind": self.adapter.kind},
            "eeg": {
                "a": round(self.a, 1),
                "sqi": round(self.sqi, 1),
                "ei": None if not math.isfinite(self.ei) else round(self.ei, 3),
                "holding": bool(getattr(self.adapter, "holding", False)),
                "curve": curve,
            },
            "bci": {
                **self.fsm.live(),
                "fatigue": self.fatigue.to_dict(),
                "calib": self.calibrator.to_dict(),
                "last": self.last_result,
                "active": self._fsm_active(),
                "armed": self.armed,
            },
            "game": g,
            "minigame": self.minigame.to_dict() if self.minigame is not None else None,
            "events": list(self.events)[-6:],
        }
        self.version += 1


# ---------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "FocusMonopoly/1.0"
    session: Session = None            # type: ignore[assignment]

    def log_message(self, fmt, *args):  # 静音访问日志
        pass

    # ---- 响应工具 ----
    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: str, ctype: str) -> None:
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            self._json({"error": "not found"}, 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ---- GET ----
    def do_GET(self):
        p = self.path.split("?", 1)[0]
        s = self.session
        if p in ("/", "/index.html"):
            return self._file(os.path.join(FRONTEND, "index.html"), "text/html; charset=utf-8")
        if p == "/api/board":
            return self._json({"board": BOARD_PAYLOAD})
        if p == "/api/state":
            return self._json(s.snapshot or {"version": 0})
        if p == "/api/events":
            return self._sse()
        if p == "/api/log":
            with s.lock:
                return self._json({
                    "log": list(s.engine.log),
                    "phase": s.engine.phase,
                    "round": s.engine.round,
                    "maxRounds": s.engine.max_rounds,
                    "players": [{"pid": x.pid, "name": x.name, "color": x.color}
                                for x in s.engine.players],
                })
        if p == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        self._json({"error": "not found"}, 404)

    def _sse(self) -> None:
        s = self.session
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True

        last = -1
        period = 1.0 / max(1, s.sse_hz)
        try:
            while s.running:
                snap = s.snapshot
                ver = snap.get("version", 0)
                if ver != last:
                    self.wfile.write(b"data: " + json.dumps(snap, ensure_ascii=False).encode("utf-8") + b"\n\n")
                    self.wfile.flush()
                    last = ver
                time.sleep(period)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    # ---- POST ----
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n > 0 else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}
        if not isinstance(body, dict):
            body = {}

        p = self.path.split("?", 1)[0]
        s = self.session

        if p == "/api/hold":
            s.cmds.put({"op": "hold", "holding": bool(body.get("holding"))})
        elif p == "/api/arm":
            s.cmds.put({"op": "arm" if body.get("on", True) else "disarm"})
        elif p == "/api/mg":
            s.cmds.put({"op": "mg", "cmd": body if isinstance(body, dict) else {}})
        elif p == "/api/abort":
            s.cmds.put({"op": "abort"})
        elif p == "/api/action":
            s.cmds.put({"op": "action", "type": body.get("type"), "idx": body.get("idx")})
        elif p == "/api/start":
            s.cmds.put({"op": "start_game", "rounds": body.get("rounds")})
        elif p == "/api/calibrate":
            s.cmds.put({"op": "calibrate", "action": body.get("action", "start")})
        elif p == "/api/poor_contact":
            s.cmds.put({"op": "poor_contact", "seconds": body.get("seconds", 2.0)})
        elif p == "/api/reset":
            s.cmds.put({"op": "reset"})
        else:
            return self._json({"error": "not found"}, 404)

        self._json({"ok": True})

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()


# ---------------------------------------------------------------------- 入口
def serve(cfg: Optional[dict] = None, open_browser: bool = True) -> None:
    cfg = cfg or settings.load()
    session = Session(cfg)
    Handler.session = session

    host = str(cfg["server"].get("host", "127.0.0.1"))
    port0 = int(cfg["server"].get("port", 8777))

    httpd = None
    for port in range(port0, port0 + 12):
        try:
            httpd = ThreadingHTTPServer((host, port), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        raise SystemExit(f"端口 {port0}..{port0 + 11} 均被占用，请修改 config/default.json")
    httpd.daemon_threads = True

    threading.Thread(target=session.run, daemon=True).start()

    url = f"http://{host}:{port}/"
    print("=" * 62)
    print("  专注力大富翁 · demo")
    print(f"  数据源   {session.device_name}")
    print(f"  地址     {url}")
    print("  操作     按住空格 = 保持专注，松开 = 落骰")
    print("=" * 62)

    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        session.stop()
        httpd.server_close()


if __name__ == "__main__":
    serve()
