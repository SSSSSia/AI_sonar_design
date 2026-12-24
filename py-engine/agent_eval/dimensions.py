"""仅限本地公开示例。重放五份冻结规划，核对 A1 与 A2 上下文及本地模型回件。"""
from __future__ import annotations

import argparse
import csv
import io
import re
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agents.a1_requirement import agent
from agents.a2_scheme.agent import A2Agent, _prepare, _review_context, _subject
from agents.a2_scheme import evidence
from agents.retrieval_context import pack_context
from . import live, report

ROOT = live.ROOT
BASE = ROOT / "output" / "agent-paired-scope"
RESULTS = ROOT / "docs" / "reviews"
OLD = RESULTS / "agent-paired-scope.json"
OUT = ROOT / "output" / "agent-dimensions"
SCOPE = ["fixed"]


def paired(ix, raw, plan):
    def retrieve(queries, scope):
        assert scope == SCOPE
        return [live.retrieval(ix.search(queries[0], top_k=3))]

    def run():
        llm = SimpleNamespace(chat=lambda *a, **kw: plan)
        return agent.A1Agent(llm, kb_batch=retrieve, max_workers=1).run({"raw_text":raw}, kb_ids=SCOPE)

    with patch.object(agent, "_dimension_request", return_value=None):
        before = run()
    return before, run()


def replay():
    ix = live.index()
    frozen = report.read(OLD)
    for key, raw in frozen["briefs"].items():
        path = BASE / f"{key}-after.json"
        old = report.read(path)
        assert live.sha(path.read_bytes()) == frozen["outputs"]["after"][key]["raw_sha256"]
        assert raw == live.dataset()[key][0]
        first, second = paired(ix, raw, old["calls"][0]["answer"])
        assert canonical(first) == canonical(old["ir1"])
        yield key, old, second


def canonical(ir1):
    return {
        **ir1, "retrieval_trace": [
            {**t, "attempts":[{k:v for k,v in a.items() if k != "elapsed_ms"} for a in t["attempts"]]}
            for t in ir1["retrieval_trace"]
        ]}


def generate():
    sys.path.insert(0, str(ROOT / "scripts"))
    from eval_agent import isolate_child_processes
    isolate_child_processes()
    OUT.mkdir(exist_ok=True)
    with live.serve() as client:
        for key, old, changed in replay():
            if canonical(old["ir1"]) == canonical(changed):
                continue
            target = OUT / f"{key}.json"
            if target.exists():
                raise FileExistsError(target)
            model = live.Local(client)
            model.calls.append(old["calls"][0])  # A1 规划固定，只新生成 A2 的抽取和文稿
            print(key, flush=True)
            result = A2Agent(model).run(changed)
            assert len(model.calls) == 3 and not any(x["error"] for x in model.calls)
            data = {"ir1":changed, "ir2":result, "calls":model.calls, "model":live.DIGEST,
                    "case":key, "options":live.OPTIONS,
                    "queries":[a["query"] for t in changed["retrieval_trace"] for a in t["attempts"]]}
            with target.open("x", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)


def setup():
    os.environ["SONAR_CONTEXT_TOKENS"] = "32768"
    os.environ.pop("SONAR_TOKENIZER_JSON", None)


# 手册专节和逐字核查项。评分不调用生产匹配函数。
TARGETS = {
    "尾绳": ("sec23", "半径：2.5 mm", "长度：10000 mm"),
    "声阵段": ("sec24", "外半径：13.5 mm", "单段长度：24000 mm"),
    "前减振段": ("sec25", "半径：13.0 mm", "长度：10000 mm"),
    "变径汇流头": ("sec26", "最大半径：19.75 mm", "长度：约500 mm"),
    "传输缆": ("sec27", "半径：8.0 mm", "长度：10000 mm"),
    "水密航插": ("sec28", "最大半径：19.75 mm", "长度：1500 mm"),
    "水听器": ("sec30", "半径：7.5 mm", "长度：80 mm"),
    "姿态压力传感器": ("sec31", "半径：8.5 mm", "长度：120 mm"),
}
NEGATIVES = ("阵板", "平面换能器基座", "拖鱼稳定翼")


def context(ir1):
    selected, reviews = evidence.objectives(ir1["objectives"])
    known = {o["dimension"]:o["value"] for o in selected.values()}
    hints = _review_context("", ir1["missing_items"]) + _subject(ir1)
    return _prepare(ir1, known, hints, reviews)[0]


def visible_in(pack, part):
    location, *snippets = TARGETS[part]
    return int(any(r["doc_id"] == "manual" and r["location"] == location and
                   all(s in r["snippet"] for s in snippets) for r in pack.documents))


def metrics(ir1, idx, part=None, absent=False):
    pack = context(ir1)
    trace = ir1["retrieval_trace"]
    assert len(trace) <= 8 and sum(len(t["attempts"]) - 1 for t in trace) <= 2
    assert all(1 <= len(t["attempts"]) <= 2 for t in trace)
    assert pack.usage["used_chars"] <= pack.usage["budget_chars"]
    focus = trace[idx]
    location = TARGETS[part][0] if part else ""
    hit = visible_in(pack, part) if part else ""
    return dict(query=focus["query"], calls=sum(len(t["attempts"]) for t in trace),
                decision=focus["decision"], stop=focus["stop_reason"],
                missing_flag=int(focus["decision"] == "review") if absent else "",
                chars=pack.usage["used_chars"], target=location, visible=hit,
                refs=" ".join(d["location"] for d in pack.documents))


def controlled():
    ix = live.index()
    for part in (*TARGETS, *NEGATIVES):
        query = f"{part}的精确尺寸参数（外径、内径、长度、壁厚）"
        plan = json.dumps({"objectives":[], "missing_items":[], "sub_queries":[
            query, "系统总体组成与结构布局", "装配关系与顺序", "材料与工艺约束"]})
        before, after = paired(ix, query, plan)
        versions = {"before": before, "after": after}
        if part in TARGETS:
            # 仅对副本排序，让打包器收到按原顺序排列的候选。
            check = agent._prioritize_dimensions
            with patch.object(agent, "_prioritize_dimensions",
                              side_effect=lambda request, rows: check(request, rows.copy())):
                _, lookup = paired(ix, query, plan)

            def attempts(ir):
                return [[a["query"] for a in step["attempts"]] for step in ir["retrieval_trace"]]

            assert attempts(lookup) == attempts(after)
            versions["lookup_only"] = lookup
        for version, ir1 in versions.items():
            row = dict(group="controlled", key=part, version=version, **metrics(
                ir1, 0, part if part in TARGETS else None, part in NEGATIVES))
            if part in TARGETS:
                for budget in (1024, 2048, 12000):
                    pack = pack_context(ir1, budget)
                    assert len(pack.text) == pack.usage["used_chars"] <= budget
                    row[f"visible_{budget}"] = visible_in(pack, part)
                assert row["visible_12000"] == row["visible"]
            yield row


def model_rows():
    baseline = report.read(OLD)
    assert baseline["run"]["digest"] == live.DIGEST and baseline["run"]["options"] == live.OPTIONS
    for key, old, changed in replay():
        path = BASE / f"{key}-after.json"
        reuse = canonical(old["ir1"]) == canonical(changed)
        for version in ("before", "after"):
            data, origin = old, "frozen"
            if version == "after":
                if reuse:
                    origin = "unchanged"
                else:
                    path = OUT / f"{key}.json"
                    data, origin = report.read(path), "local"
                    assert data["model"] == live.DIGEST and data["options"] == live.OPTIONS
                    assert data["calls"][0] == old["calls"][0] and canonical(data["ir1"]) == canonical(changed)
            ir1, ir2 = data["ir1"], data["ir2"]
            pack = context(ir1)
            assert pack.usage == ir2["context_usage"] and pack.text
            calls = data["calls"][1:]
            assert [c["phase"] for c in calls] == ["extract", "document"]
            assert all(any(pack.text in m["content"] for m in c["messages"]) for c in calls)
            title = re.search(r"^#\s+(.+)$", ir2["design_document"], flags=re.M)
            device = ir2.get("device_type")
            assert device and title
            spec = baseline["spec"][key]
            saved = report.plan_record(data, path, spec)
            scored = report.score(spec, saved)
            if version == "before":
                assert scored == baseline["scores"]["after"][key]
            reviews = [c for r in ir2.get("parameter_reviews", []) if r["reason"] == "unverified"
                       for c in r["candidates"]]
            yield dict(group="model", key=key, version=version, origin=origin,
                       **metrics(ir1, 1, "水听器" if key == "array" else None),
                       fields=scored["fields"], phrases=scored["phrases"],
                       document=int(scored["document"]), truncated=scored["truncated"],
                       open_candidates=len(reviews), located=sum(bool(c.get("source_ref")) for c in reviews),
                       adopted=sum(p["source_type"]=="case" for p in ir2["parameters"]),
                       a2_inputs=sum(c["input"] for c in calls),
                       a2_outputs=sum(c["output"] for c in calls),
                       title_match=int(device in title[1]), sha256=saved["raw_sha256"])

def write_tables():
    rows = [*controlled(), *model_rows()]
    table = RESULTS / "检索证据决策与上下文对照.csv"
    columns = list(dict.fromkeys(k for row in rows for k in row))
    lines = [
        "# 检索证据决策与上下文对照",
        "",
        "## 本地模型业务回放",
        "",
        "沿用 agent-paired-scope 的五份 Qwen3 8B 查询规划、需求、字段别名和文字规则。"
        "固定手册为 06a5c0f 中的拖曳线列阵资料，使用项目 BM25 每问前三段。"
        "前后仅切换 A1 对点名部件尺寸的候选检查。先逐份比对旧 IR1，忽略耗时。"
        "状态 document 表示命中原文，decision=review 表示仍欠缺该部件尺寸的直接证据。",
        "",
        "四份 IR1 变化后，用本机相同权重重跑 A2 的参数抽取与方案撰写，共八次调用。"
        "拖鱼的规划只泛问各部件，输入完全相同，复用旧回件。温度 0，种子 20261222，模型窗口 12288。"
        "A2 按上一轮同一上下文配置打包，另核对每次实际输入与预留输出没有超过模型窗口。",
        "",
        "| 五组任务合计 | 原策略 | 部件尺寸检查 |",
        "|---|---:|---:|",
    ]
    def total(group, key, variant):
        return sum(r[key] or 0 for r in rows if r["version"] == variant and r["group"] == group)
    def show(group, key, name):
        lines.append(f"| {name} | {total(group,key,'before')} | {total(group,key,'after')} |")
    for r in rows:
        if r.get("origin"):
            path = OUT / (r["key"]+".json") if r["origin"]=="local" else BASE / (r["key"]+"-after.json")
            assert all(c["input"]+c["max_tokens"] <= live.OPTIONS["num_ctx"] for c in report.read(path)["calls"])
    for key, label in [
        ("fields", "指定字段通过数，满分 27"), ("phrases", "文字要求命中数，满分 21"),
        ("document", "成功生成方案数"), ("truncated", "输出触及长度上限次数"),
        ("open_candidates", "未通过文献核验的候选数"), ("located", "其中可回切出处的候选数"),
        ("adopted", "作为文献参数采用数"), ("calls", "知识库调用次数"),
        ("chars", "交付给 A2 的检索包字符数"), ("a2_inputs", "A2 两阶段输入 token 数"),
        ("a2_outputs", "A2 两阶段输出 token 数"), ("title_match", "标题含本次设备名，满分 5")]:
        show("model", key, label)
    lines.extend([
        "",
        "两版共十份记录，逐次核对抽参与撰写两次请求均包含同一检索包。标题按设备名原词匹配，"
        "侧扫声呐两版标题均写成拖曳线列阵。该项用于解释字段和文字命中的局限，不改变原有评分。",
        "",
        "水听器问题原先返回耐压和拉力等相关段落，新版把专节 sec30 的半径与长度原文交到 A2。"
        "外护套只有上限和约值，另外两种设备也缺对应尺寸专节，这三项转入待核。"
        "同名或同段不能保证数值、单位与当前工况一致，检索候选不能自动转成设计值。",
        "",
        "字段多通过的一项来自 seal。两版均已有阵元间距 750 mm，旧回件同时有空值别名“水听器间距”，"
        "原评分器判为 unreadable。新回件没有该别名。该差异不能解释为新抽取到一个正确尺寸。"
        "旧回件中曾把破断拉力下限提交为单值，也曾以同一声阵段外半径引文佐证多种外护套尺寸，核验均拒绝。"
        "五组均未产生已核实的文献值。待核总数下降，能回切出处的候选也减少，尚未证明方案质量提高。",
        "",
        "## 同一手册的受控回放",
        "",
        "人工构造同一问法，逐一询问八个有专节的部件和三个没有对应专节的部件。"
        "每组四条初查，只改变部件名称。手册专节评分独立检查 A2 最终可见的原文和出处，"
        "同时出现该节半径与长度两条指定原句才计中。保留最大值、约值等限定词。"
        "未要求手册实际提供内径、外径和壁厚的完整答案，未调用模型。",
        "",
        "| 受控回放 | 原策略 | 部件尺寸检查 |",
        "|---|---:|---:|",
    ])
    show("controlled", "visible", "目标专节与两条原句均可见，满分 8")
    show("controlled", "missing_flag", "无专节转待核，满分 3")
    show("controlled", "calls", "11 组知识库调用次数")
    lines.extend([
        "",
        "### 补查回来的证据能否进入有限上下文",
        "",
        "同一批八题按三档字符上限回放原文打包。每格均要求目标专节、半径和长度两句可见。"
        "中列 lookup_only 和右列逐题发出相同查询，仅右列将匹配专节优先交给打包器。"
        "预算指检索包字符数，包含来源与分隔符。没有调整默认值，也没有为这张表调用语言模型。",
        "",
        "| 检索包上限 | 原策略 | 检查并补查，保留原顺序 | 检查并补查，优先匹配段落 |",
        "|---:|---:|---:|---:|",
    ])
    for budget in (1024, 2048, 12000):
        counts = [sum(r[f"visible_{budget}"] for r in rows
                      if r["group"] == "controlled" and r["key"] in TARGETS and r["version"] == mode)
                  for mode in ("before", "lookup_only", "after")]
        lines.append(f"| {budget:,} 字符 | " + " | ".join(f"{v}/8" for v in counts) + " |")
    lines.extend([
        "",
        "本轮增加了查询和上下文开销，每个子查询仍最多补查一次，每个任务最多两次。"
        "八个目标来自同一手册，题目模板一致，只用于回归。两张表都未使用线上 GraphRAG，"
        "不能外推到生产知识库、通用问句或人工方案评分。单个部件至少命中一个点名尺寸时即作为候选，"
        "不保证查询中每个尺寸都齐全，也不证明符合当前工况。"
        "检查限于中文、部件名位于问句开头的尺寸题，须含“尺寸”或至少两个不同的尺寸词。"
        "单独问某一长度、英文问句和未解析出的部件名沿用原策略。非标准标题、表格和跨段陈述可能漏判。"
        "半径词只引导检索，不能据此换算或直接填入外径。",
        "",
        "## 复算",
        "",
        "在 py-engine 运行 `python -B -X utf8 -m agent_eval.dimensions`，默认复算并比对已保存的两张表，遇到差异时停止。"
        "CSV 中 frozen 是旧回件，local 是新生成的 A2，unchanged 是沿用的旧回件，controlled 是受控构造。"
        "SHA256 对应各自原始模型回件。旧包保留在 output/agent-paired-scope，新包在 output/agent-dimensions。"
        "只有在新的空目录下复现实测时才使用 `--generate --output <新目录>`，不会覆盖原始回件。",
    ])
    if OUT == ROOT / "output" / "agent-dimensions":
        buf = io.StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
        files = {table: buf.getvalue().encode("utf-8-sig"),
                 table.with_suffix(".md"): ("\n".join(lines)+"\n").encode("utf-8")}
        for path, contents in files.items():
            if path.exists() and path.read_bytes() != contents:
                raise ValueError(f"保存的评测表与回放不一致，未覆盖 {path}")
        for path, contents in files.items():
            if not path.exists():
                with path.open("xb") as handle:
                    handle.write(contents)
    print("\n".join(line for line in lines if line.startswith("|")))


if __name__ == "__main__":
    setup()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output:
        OUT = args.output.resolve()
    if args.generate:
        if OUT.exists() and any(OUT.iterdir()):
            parser.error("新生成必须使用空目录，以保护旧回件")
        generate()
    write_tables()
