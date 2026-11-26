"""信号处理管线编排：Frame → AttentionSample。

窗口 1.0 s，步长 0.25 s（4 Hz 更新），与设计文档 18.1 一致。
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from ..acquisition.base import AttentionSample, Frame
from . import artifact, features, quality
from .normalize import Normalizer
from .preprocess import StreamingFilter, re_reference


def _median3(seq: list[float]) -> float:
    if not seq:
        return 0.0
    xs = sorted(seq[-3:])
    return float(xs[len(xs) // 2])


class SignalProcessor:
    def __init__(self, cfg: dict | None = None, normalizer: Optional[Normalizer] = None):
        cfg = cfg or {}
        self.cfg = cfg
        self.window_s = float(cfg.get("window_s", 1.0))
        self.step_s = float(cfg.get("step_s", 0.25))
        self.ema_alpha = float(cfg.get("ema_alpha", 0.25))
        self.max_step = float(cfg.get("max_step_score", 8.0))
        self.primary = cfg.get("primary_channels", ["F3", "F4"])
        self.artifact_cfg = cfg.get("artifact", {})

        # 滤波参数：配置文件里两种写法都认（band_lo / band_low、notch / line_freq），
        # 免得改了 config 却不生效
        self.band_low = float(cfg.get("band_low", cfg.get("band_lo", 0.5)))
        self.band_high = float(cfg.get("band_high", cfg.get("band_hi", 45.0)))
        self.line_freq = float(cfg.get("line_freq", cfg.get("notch", 50.0)))

        # 归一化锚点同样从配置读，否则 config 里的 ei_rest / ei_focus 改了也不生效
        if normalizer is not None:
            self.normalizer = normalizer
        else:
            self.normalizer = Normalizer(
                ei_rest=float(cfg.get("ei_rest", -1.20)),
                ei_focus=float(cfg.get("ei_focus", 0.20)),
                sd_rest=float(cfg.get("sd_rest", 0.25)),
                sd_focus=float(cfg.get("sd_focus", 0.20)),
            )
        self.filter: Optional[StreamingFilter] = None
        self.labels: list[str] = []
        self._buf = np.zeros((0, 0))
        self._since = 0
        self._win_n = 0
        self._step_n = 0
        self._ema: Optional[float] = None
        self._recent: list[float] = []
        self._last_a = 50.0
        self._idx: list[int] = []

    # ------------------------------------------------------------------
    def _ensure(self, frame: Frame) -> None:
        if self.filter is not None:
            return
        self.labels = list(frame.labels) if frame.labels else [f"CH{i}" for i in range(frame.channels.shape[0])]
        self.filter = StreamingFilter(frame.fs, **{
            k: v for k, v in {
                "low": self.band_low,
                "high": self.band_high,
                "notch": self.line_freq,
            }.items()
        })
        self._win_n = int(round(self.window_s * frame.fs))
        self._step_n = int(round(self.step_s * frame.fs))
        self._buf = np.zeros((frame.channels.shape[0], 0))

        picks = [self.labels.index(lb) for lb in self.primary if lb in self.labels]
        self._idx = picks if picks else list(range(len(self.labels)))

    def reset(self) -> None:
        self.filter = None
        self._buf = np.zeros((0, 0))
        self._since = 0
        self._ema = None
        self._recent = []

    # ------------------------------------------------------------------
    def push(self, frame: Frame) -> Optional[AttentionSample]:
        self._ensure(frame)
        assert self.filter is not None

        x = re_reference(frame.channels, self.labels)
        y = self.filter.apply(x)

        self._buf = np.concatenate([self._buf, y], axis=1) if self._buf.size else y
        self._since += y.shape[1]

        if self._buf.shape[1] < self._win_n:
            return None
        if self._since < self._step_n:
            return None
        self._since = 0

        win = self._buf[:, -self._win_n:]
        if self._buf.shape[1] > self._win_n * 3:
            self._buf = self._buf[:, -self._win_n * 2:]

        rep = artifact.detect(win, frame.fs, self.artifact_cfg)
        sqi = quality.compute_sqi(rep)
        t = frame.t0 + frame.duration

        if not rep.ok:
            # 坏窗不参与计分，专注度保持上一有效值
            return AttentionSample(t=t, a=self._last_a, sqi=sqi, bands={}, ei=float("nan"))

        sub = win[self._idx, :]
        powers = features.average_bands(sub, frame.fs)
        ei = features.engagement_index(powers)
        raw = self.normalizer.to_score(ei)

        self._recent.append(raw)
        med = _median3(self._recent)
        self._ema = med if self._ema is None else self._ema + self.ema_alpha * (med - self._ema)

        # 限幅：单步变化不超过 max_step，避免单窗异常导致指标跳变
        if self._recent and abs(self._ema - self._last_a) > self.max_step:
            self._ema = self._last_a + np.sign(self._ema - self._last_a) * self.max_step

        a = float(max(0.0, min(100.0, self._ema)))
        self._last_a = a

        return AttentionSample(t=t, a=a, sqi=sqi,
                               bands={k: round(v, 3) for k, v in powers.items()},
                               ei=float(ei))

    # ------------------------------------------------------------------
    def feed_ei(self, ei: float) -> float:
        """校准用：直接把 EI 喂进归一化器。"""
        return self.normalizer.to_score(ei)
