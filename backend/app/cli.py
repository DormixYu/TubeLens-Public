"""Command line helpers: run a discovery scan without starting the web server.

Examples:
    .venv/bin/python -m app.cli scan-all
    .venv/bin/python -m app.cli scan 1
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import db, discovery
from .settings_store import get_settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tubelens", description="TubeLens CLI：无需启动网页服务即可执行主题扫描。")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("scan-all", help="扫描所有已启用且开启自动扫描的主题（忽略时间间隔）")
    p_one = sub.add_parser("scan", help="扫描指定主题")
    p_one.add_argument("topic_id", type=int)
    args = parser.parse_args(argv)

    db.init_db()
    settings = get_settings(include_secret=True)
    if args.command == "scan-all":
        rows = db.query_all("SELECT id FROM topics WHERE enabled = 1 AND auto_scan = 1 ORDER BY id")
        results = []
        for r in rows:
            try:
                results.append(asyncio.run(discovery.scan_topic(r["id"], settings)))
            except Exception as exc:
                results.append({"topic_id": r["id"], "error": str(exc)})
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0
    if args.command == "scan":
        try:
            result = asyncio.run(discovery.scan_topic(args.topic_id, settings))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        except Exception as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
