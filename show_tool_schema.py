# -*- coding: utf-8 -*-
"""导出 / 校验 tools_schema.json（LLM 可见契约快照）。

schema 唯一来源是 schemas.py 的 _TOOL_SCHEMAS；本脚本只做两件事：
  · 无参数：写出 tools_schema.json 快照
  · --check：比对快照与常量，漂移则 exit 1（CI / 发版前守门）
"""

import json
import os
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from schemas import _TOOL_SCHEMAS

SNAPSHOT_PATH = os.path.join(_ROOT, "tools_schema.json")


def build_snapshot() -> dict:
    """把固化契约拼成旧格式快照（含 type/function 外壳，便于对拍）。"""
    result = {}
    for name, spec in _TOOL_SCHEMAS.items():
        result[name] = {
            "type": "function",
            "function": {
                "name": name,
                "description": spec["description"],
                "parameters": spec["input_schema"],
            },
        }
    return result


def main() -> int:
    snapshot = build_snapshot()
    payload = json.dumps(snapshot, indent=2, ensure_ascii=False)

    if "--check" in sys.argv:
        try:
            with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
                current = json.dumps(
                    json.load(f), indent=2, ensure_ascii=False,
                )
        except (OSError, ValueError):
            current = ""
        if current != payload:
            print("tools_schema.json 与 schemas.py 不一致：请重跑本脚本")
            return 1
        # meta.tools 是 UI 卡片描述，也必须与 schema 同源（否则旧短描述漂移）
        try:
            with open(os.path.join(_ROOT, "plugin.json"), encoding="utf-8") as f:
                meta_tools = json.load(f).get("meta", {}).get("tools", [])
        except (OSError, ValueError):
            meta_tools = []
        drift = [
            e.get("name") for e in meta_tools
            if e.get("name") in _TOOL_SCHEMAS
            and e.get("description") != _TOOL_SCHEMAS[e["name"]]["description"]
        ]
        if drift:
            print(f"plugin.json meta.tools 描述漂移：{drift}（请同步 schemas.py）")
            return 1
        print(f"tools_schema.json / meta.tools 校验通过（{len(snapshot)} 个工具）")
        return 0

    with open(SNAPSHOT_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(payload + "\n")
    print(f"已保存 {SNAPSHOT_PATH}（{len(snapshot)} 个工具）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
