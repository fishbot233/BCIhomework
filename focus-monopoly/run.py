#!/usr/bin/env python3
"""启动入口。

    python run.py              启动并自动打开浏览器
    python run.py --no-open    只启动服务
    python run.py --port 9000  换端口
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backend import settings          # noqa: E402
from backend.app import serve        # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="专注力大富翁 demo")
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--port", type=int, default=None, help="覆盖端口")
    ap.add_argument("--config", default=None, help="额外配置文件路径")
    args = ap.parse_args()

    cfg = settings.load(args.config)
    if args.port:
        cfg["server"]["port"] = args.port
    serve(cfg, open_browser=not args.no_open)


if __name__ == "__main__":
    main()
