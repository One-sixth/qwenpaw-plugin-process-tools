# -*- coding: utf-8 -*-
"""导出 tools_schema.json（LLM 可见契约的可读快照，供人工核查）。

schema 唯一来源是 schemas.py 的 _TOOL_SCHEMAS；本脚本无参数写出快照。
不做漂移校验——快照是给人看的副本，不是守门员。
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
    with open(SNAPSHOT_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(payload + "\n")
    print(f"已保存 {SNAPSHOT_PATH}（{len(snapshot)} 个工具）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
