"""审阅意见路由的对照评测。只运行本文件的合成样例，不接审批或读取项目数据。

在 py-engine 目录执行 python -m services.review_routing 即可离线测规则。
额外传 --live 并设置 TYPESAFE_API_KEY 才向 TypeSafe 发送内置样例，可能产生费用。
"""

from __future__ import annotations

import argparse
import json
import os
import re
from statistics import median
from time import perf_counter

import httpx


# 仅用于验收评测流程，样例及标签都由开发者编制，不能估计实际生产准确率。
CASES = (
    ("原始要求缺少设备适用环境，请补查任务说明。", "a1"),
    ("材料手册没有核对过，请重新检索依据。", "a1"),
    ("任务最初指的是室外使用，重新解析需求。", "a1"),
    ("已有依据齐全，请重写方案的选型理由。", "a2"),
    ("说明书中的装配步骤顺序写反了，修正文档。", "a2"),
    ("请把已确认的两种方案整理成对比表。", "a2"),
    ("确认的参数都保留，只重建三维模型。", "a3"),
    ("CAD 模型的显示颜色不对，改成蓝色。", "a3"),
    ("调整示意图中组件的显示布局，尺寸保持不变。", "a3"),
    ("把孔距从 12 mm 改成 18 mm，再生成 CAD。", "review"),
    ("重写方案，顺便把承载上限提高一倍。", "review"),
    ("这版看起来不太对，处理一下。", "review"),
)
CRITERIA = {
    "a1": "需重新理解原始需求，或补查资料、依据。",
    "a2": "依据充分，仅修改设计方案、说明文档或理由。",
    "a3": "确认参数不变，仅修改 CAD 几何或显示效果。",
    "review": "信息不清、冲突、混合请求或涉及改动已确认的设计值，请人工确认或结构化改参。",
}
MIN_CONFIDENCE = 0.8  # 评测预设，未使用真实数据校准。
ENDPOINT = "https://api.typesafe.ai/v1/systemone"


def _rule(text: str) -> str:
    if re.search(r"改[为成]|调[到至]|提高|降低|加倍|增大|缩小", text):
        return "review"
    matches = [r for r, pattern in (
        ("a1", r"补查|检索|查证|解析需求"),
        ("a2", r"方案|说明书|文档"),
        ("a3", r"CAD|三维|模型|显示|几何"),
    ) if re.search(pattern, text, re.IGNORECASE)]
    return matches[0] if len(matches) == 1 else "review"


def _jev(index: int, key: str) -> str | None:
    # 只用内置编号选题，不接受文件、任意文本或自定义 URL。不发送参考标签。
    payload = {
        "model": "jev-latest",
        "state": CASES[index][0],
        "questions": {"route": {
            "type": "choice",
            "instructions": "判断这条审阅意见最适合的处理环节。涉及设计数值变化时优先 review。",
            "criteria": CRITERIA,
        }},
    }
    res = httpx.post(ENDPOINT, headers={"Authorization": f"Bearer {key}"},
                     json=payload, timeout=15, follow_redirects=False, trust_env=False)
    res.raise_for_status()
    answer = res.json()["answers"]["route"]
    if answer["type"] != "choice" or answer["choice"] not in CRITERIA:
        raise ValueError("未知路由响应")
    confidence = answer["confidence"]
    if type(confidence) not in (float, int) or not 0 <= confidence <= 1:
        raise ValueError("非法置信度")
    return answer["choice"] if confidence >= MIN_CONFIDENCE else None


def _report(key: str = "") -> dict:
    rows = []
    for i, (text, expected) in enumerate(CASES):
        start = perf_counter()
        try:
            route = _jev(i, key) if key else _rule(text)
            status = "abstain" if route is None else "ok"
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            # 拒判并单列错误。禁止输出原响应、异常文本或认证信息。
            route, status = None, "error"
        rows.append({"id": i + 1, "expected": expected, "route": route, "status": status,
                     "ms": round((perf_counter() - start) * 1000, 3)})
    return {
        "method": "jev-latest" if key else "rules",
        "min_confidence": MIN_CONFIDENCE if key else None,
        "n": len(rows),
        "hits": sum(r["route"] == r["expected"] for r in rows),
        "abstentions": sum(r["status"] == "abstain" for r in rows),
        "errors": sum(r["status"] == "error" for r in rows),
        "wrong_auto": sum(r["route"] in ("a1", "a2", "a3") and r["route"] != r["expected"]
                          for r in rows),
        "median_ms": round(median(r["ms"] for r in rows), 3),
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", help="额外调用 Jev 评测 12 个合成样例，可能收费")
    args = parser.parse_args(argv)
    key = os.getenv("TYPESAFE_API_KEY", "").strip() if args.live else ""
    if args.live and not key:
        parser.error("--live 需要设置 TYPESAFE_API_KEY")
    results = [_report()]
    if args.live:
        results.append(_report(key))
    print(json.dumps({"synthetic_only": True, "results": results}, indent=2))
    if any(result["errors"] for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
