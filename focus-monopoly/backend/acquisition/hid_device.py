"""JL-EEG-NF-I 直读适配器（占位实现）。

设备事实（摘自《脑电生物反馈仪使用说明书》V1.0）
---------------------------------------------
- 型号：JL-EEG-NF-I，江西杰联医疗设备有限公司
- 通道（8）：A1、A2、F3、F4、C3、C4、O1、O2（A1/A2 为耳夹参考）
- 传输：USB，采用 **HID 协议**（非串口、非蓝牙）
- 模拟前端：高通 1 Hz、低通 100 Hz、50 Hz 陷波，噪声 ≤5 µVpp，CMRR ≥80 dB
- 官方软件：EEG 软件终端-服务端（采集/存 BDF/运算服务）+ 训练端（反馈训练）
- 「运算服务」可把数据通过网络接口发送给训练端，但协议未在说明书中公开

当前阻塞点
----------
说明书未给出 HID 报告描述符（report descriptor）与数据帧格式，因此无法
凭空写出正确的解析代码。要打通直读，需要按下面顺序做：

  1. 在 Windows 设备管理器里查到放大器的 VID/PID
  2. 用 Wireshark + USBPcap 抓一段官方服务端的通信，导出报告描述符
  3. 确认每包样本数、位深、通道排列、是否有包头/校验
  4. 按实测结果补全 parse_report()

在完成第 1–4 步之前，本类只负责「把设备枚举出来、把失败原因说清楚」，
不做任何猜测性解析——错误的解析比没有解析更危险。
"""

from __future__ import annotations

import time
from typing import Optional

from .base import DeviceAdapter, DeviceError, Frame

# 说明书标称的通道顺序（仅供参考，实际以抓包为准）
CHANNELS = ["A1", "A2", "F3", "F4", "C3", "C4", "O1", "O2"]

# 待实测填写
DEFAULT_VID = None
DEFAULT_PID = None
ASSUMED_FS = 256.0          # 说明书未标注采样率，BDF 常见档位，需实测确认
BYTES_PER_SAMPLE = 3        # 若为 24 位整型则 3，需实测确认


class JLEegHidAdapter(DeviceAdapter):
    name = "hid:JL-EEG-NF-I"
    kind = "raw"

    def __init__(self, vid: Optional[int] = None, pid: Optional[int] = None):
        self.vid = vid or DEFAULT_VID
        self.pid = pid or DEFAULT_PID
        self._dev = None
        self._open = False
        self._buf = b""

    # ---- 枚举 ----
    @staticmethod
    def enumerate_devices() -> list[dict]:
        """列出本机 HID 设备，帮助定位放大器的 VID/PID。"""
        try:
            import hid  # type: ignore
        except ImportError as exc:
            raise DeviceError(
                "缺少 hidapi 依赖。请执行：pip install hidapi，"
                "或在 Windows 上使用 `py -m pip install hidapi`。"
            ) from exc
        out = []
        for d in hid.enumerate():
            out.append({
                "vendor_id": d.get("vendor_id"),
                "product_id": d.get("product_id"),
                "manufacturer": d.get("manufacturer_string"),
                "product": d.get("product_string"),
                "path": d.get("path"),
            })
        return out

    # ---- DeviceAdapter ----
    def open(self) -> None:
        # 先查依赖再查配置：新手最容易漏的是 hidapi，而不是 VID/PID
        try:
            import hid  # type: ignore
        except ImportError as exc:
            raise DeviceError("缺少 hidapi 依赖，请先 pip install hidapi") from exc

        if self.vid is None or self.pid is None:
            raise DeviceError(
                "尚未配置 JL-EEG-NF-I 的 VID/PID。请先运行 "
                "`python -m backend.tools.probe_hid` 枚举 HID 设备，"
                "确认放大器后把 VID/PID 填进配置的 device.hid_vid / device.hid_pid。"
            )

        self._dev = hid.device()
        try:
            self._dev.open(self.vid, self.pid)
        except Exception as exc:
            raise DeviceError(f"打开 HID 设备失败 (VID={self.vid:#x}, PID={self.pid:#x}): {exc}") from exc
        self._dev.set_nonblocking(1)
        self._open = True
        self._buf = b""

    def close(self) -> None:
        if self._dev is not None:
            try:
                self._dev.close()
            except Exception:
                pass
        self._dev = None
        self._open = False

    def poll(self) -> Optional[Frame]:
        if not self._open or self._dev is None:
            return None

        report = self._dev.read(64, timeout_ms=0)
        if not report:
            return None

        self._buf += bytes(report)
        samples, self._buf = self._frame_from_buffer(self._buf)
        if samples is None or samples.shape[1] == 0:
            return None

        return Frame(t0=time.monotonic() - samples.shape[1] / ASSUMED_FS,
                     fs=ASSUMED_FS, channels=samples, labels=list(CHANNELS))

    # ---- 待实测补全 ----
    def _frame_from_buffer(self, buf: bytes):
        """把 HID 数据流切成 (通道数 × 样本数) 的数组。

        TODO(实测后补全)：
          - 去掉包头 / 序号 / 校验
          - 24 位小端有符号解码
          - 按 CHANNELS 顺序重整为 (8, n)
        在拿到真实报告格式之前，这里保持「不解析」，直接返回空，避免喂给
        下游一段错误的波形——错误的信号会让状态机做出错误的判定，比断流更糟。
        """
        raise DeviceError(
            "JL-EEG-NF-I 的 HID 数据帧格式尚未实测确认，无法解析。\n"
            "请按 hid_device.py 顶部说明抓包后补全 _frame_from_buffer()，"
            "或改用 BDF 回放路径（acquisition.bdf_replay）先跑通全流程。"
        )
