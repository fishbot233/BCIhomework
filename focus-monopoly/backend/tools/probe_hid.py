"""HID 设备探测工具。

用途：在还没打通 JL-EEG-NF-I 直读之前，先把「设备在不在」这件事确认掉。
它会枚举本机所有 HID 设备，并按厂商/产品名里是否出现 EEG / JL / 杰联 等
关键词做一次粗筛，同时打印一条明确的下一步指令。

    python -m backend.tools.probe_hid
    python -m backend.tools.probe_hid --read 0x1234 0x5678   # 尝试读 10 秒原始报告

`--read` 只把原始字节以十六进制打印出来，不做任何解析——目的就是拿去和
官方服务端的抓包结果对照，从而反推出报告格式。
"""

from __future__ import annotations

import argparse
import sys
import time

KEYWORDS = ("eeg", "jl", "杰联", "neuro", "bio", "feedback", "mind")


def list_devices() -> int:
    print("=" * 68)
    print("HID 设备枚举")
    print("=" * 68)

    try:
        import hid  # type: ignore
    except ImportError:
        print("未安装 hidapi。安装后再来：")
        print("    pip install hidapi")
        print()
        print("没有 hidapi 也可以先看系统层面的设备列表：")
        print("    Windows: 设备管理器 → 人体学输入设备（HID）")
        print("    或者用 USBPcap + Wireshark 直接抓官方服务端的通信")
        return 1

    try:
        devices = hid.enumerate()
    except Exception as exc:                      # noqa: BLE001
        print(f"枚举失败：{exc}")
        return 1

    if not devices:
        print("没有枚举到任何 HID 设备。检查放大器是否已上电、USB 是否插好。")
        return 1

    hits = []
    seen = set()
    for d in devices:
        vid = d.get("vendor_id") or 0
        pid = d.get("product_id") or 0
        name = " ".join(str(x) for x in (
            d.get("manufacturer_string"), d.get("product_string"),
            d.get("product_string"), d.get("path"),
        ) if x)
        key = (vid, pid, d.get("product_string"))
        if key in seen:
            continue
        seen.add(key)

        suspect = any(k in name.lower() for k in KEYWORDS)
        mark = "  ← 疑似" if suspect else ""
        if suspect:
            hits.append((vid, pid, d.get("product_string")))

        print(f"  VID={vid:#06x}  PID={pid:#06x}  "
              f"{d.get('manufacturer_string') or '-':<18} "
              f"{d.get('product_string') or '-':<26}{mark}")

    print()
    if hits:
        print("疑似目标设备：")
        for vid, pid, name in hits:
            print(f"  {name}  →  VID={vid:#06x} PID={pid:#06x}")
        print()
        print("下一步：")
        print(f"  1. 用官方服务端连上设备，Wireshark(USBPcap) 抓包")
        print(f"  2. 从抓包里导出 HID Report Descriptor")
        print(f"  3. 运行  python -m backend.tools.probe_hid --read "
              f"{hits[0][0]:#06x} {hits[0][1]:#06x}")
        print("  4. 对照两者，补全 hid_device.py 的 _frame_from_buffer()")
    else:
        print("没有匹配到明显带 EEG/杰联 字样的设备。")
        print("可以按 VID/PID 自己筛：设备管理器 → 属性 → 详细信息 → 硬件 ID。")
    return 0


def read_raw(vid: int, pid: int, seconds: float = 10.0) -> int:
    try:
        import hid  # type: ignore
    except ImportError:
        print("需要 hidapi：pip install hidapi")
        return 1

    print(f"尝试打开 VID={vid:#06x} PID={pid:#06x}，读取 {seconds:.0f} 秒原始报告…")
    dev = hid.device()
    try:
        dev.open(vid, pid)
    except Exception as exc:                      # noqa: BLE001
        print(f"打开失败：{exc}")
        print("常见原因：官方服务端还占着设备（HID 独占），先把它关掉。")
        return 1

    dev.set_nonblocking(1)
    t0 = time.monotonic()
    n = 0
    try:
        while time.monotonic() - t0 < seconds:
            report = dev.read(64, timeout_ms=50)
            if not report:
                continue
            n += 1
            if n <= 12:
                print(f"  #{n:02d} len={len(report):2d}  " + " ".join(f"{b:02x}" for b in report[:32]))
            time.sleep(0.001)
    finally:
        dev.close()

    print(f"共收到 {n} 个报告。")
    if n == 0:
        print("一个报告都没收到——设备可能在等控制指令（start/stop）才会往外推数据，")
        print("这正是需要抓官方服务端通信的原因。")
    else:
        print("把上面的字节序列和抓包结果对照，就能定位包头、样本位深和通道排列。")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="JL-EEG-NF-I HID 探测")
    ap.add_argument("--read", nargs=2, metavar=("VID", "PID"), help="尝试读取原始报告，十六进制或十进制")
    ap.add_argument("--seconds", type=float, default=10.0)
    args = ap.parse_args()

    if args.read:
        vid, pid = (int(x, 0) for x in args.read)
        sys.exit(read_raw(vid, pid, args.seconds))
    sys.exit(list_devices())


if __name__ == "__main__":
    main()
