# 专注力大富翁 · BCI 课程期末作业

> 玩法与普通大富翁相同，唯一区别：**骰子由脑机接口检定的专注度决定**。
> 专注度越过阈值开始检定，跌破阈值结束，由期间的专注水平与保持时长决定骰点。

## 仓库结构

| 路径 | 内容 |
|---|---|
| [`专注力大富翁_设计说明书.md`](专注力大富翁_设计说明书.md) | 完整设计文档：需求、架构、信号链、计分模型、游戏规则、测试方案 |
| [`focus-monopoly/`](focus-monopoly/) | 可运行 demo（Python 标准库 + numpy，浏览器单文件界面） |
| [`focus-monopoly/docs/真机连接调试指南.md`](focus-monopoly/docs/真机连接调试指南.md) | JL-EEG-NF-I 接入手册：环境自检 → BDF 回放 → HID 直读 → 故障排查 |
| `output/` | 设计说明书导出产物（.docx / .html） |

## 快速开始

```bash
cd focus-monopoly
python run.py                     # 默认模拟源：按住空格蓄力
python -m backend.tests.selftest  # 42 项自检
```

没有设备也能验证完整信号链（合成一段标准 BDF 并回放）：

```bash
python -m backend.tools.make_test_bdf
python run.py --config data/test_rest_focus.bdf.config.json
```

## 三级采集路径

| 路径 | 状态 | 说明 |
|---|---|---|
| `simulator` | ✅ 默认 | 空格蓄力模拟源，用于没有设备时的开发与演示 |
| `bdf` | ✅ 可用 | 官方软件终端录制的 BDF 回放，走完整滤波→频带→EI→归一化链路 |
| `hid` | ⛔ 待逆向 | 说明书未公开 HID 报告描述符，适配器只做枚举，解析留空并如实报错 |

上层（信号处理 / 状态机 / 计分 / 游戏）不感知数据来源，换设备时只替换 `backend/acquisition/` 下的适配器。

## 未随仓库分发

- `脑电生物反馈仪说明书(2)(2).pdf` —— 厂商手册，版权归江西杰联医疗设备有限公司
- `脑电预处理基本步骤.mp4` —— 69 MB，超出常规仓库体积预期

两者都是课程参考资料；`focus-monopoly/data/` 下的 BDF 是生成物，可用 `make_test_bdf` 随时重建。
