"""Re-score frozen GraphRAG traces using only the standard library. No model, DB or network."""
from __future__ import annotations

from collections import Counter
import csv
import hashlib
import io
import json
from pathlib import Path
import re

from .metrics import fields, phrases

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/reviews"
STEM = "GraphRAG文献参数采用对照"
LABELS = {
    "scoped-old": "会话选库 · 原流程",
    "scoped-delivery": "会话选库 · 优化后",
    "summary": "SDK · 仅摘要",
    "sources": "SDK · 恢复原文",
    "updated-delivery": "SDK · 优化后",
    "probe-old": "拖鱼诊断 · 原流程",
    "probe-delivery": "拖鱼诊断 · 优化后",
}
BASE = {"scoped-delivery": "scoped-old", "updated-delivery": "sources",
        "probe-delivery": "probe-old"}
TARGETS = {"水听器长度": (80, "长度：80 mm"), "首锥长度": (150, "首锥长 150mm"),
           "尾锥长度": (100, "尾锥长 100mm")}


def read(path):
    return json.loads(path.read_text("utf8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(ok, name):
    if not ok:
        raise ValueError(f"回件核对失败，检查 {name}")


def same_ir1(ir):
    return {**ir, "retrieval_trace": [
        dict(t, attempts=[{k: v for k, v in a.items() if k != "elapsed_ms"}
                          for a in t["attempts"]]) for t in ir["retrieval_trace"]]}


def visible(record):
    docs = []
    for row in record["ir2"]["context_usage"]["entries"]:
        if row["kind"] != "document" or not row["sent_chars"]:
            continue
        source = record["ir1"]["retrieved_context"][row["index"]]
        ref = source["doc_id"] + "#" + source["location"]
        text = source["snippet"][:row["sent_chars"]]
        require(text and source.get("kind", "doc") == "doc", "原文类型")
        require(all(f"[{ref}]\n{text}" in c["messages"][-1]["content"]
                    for c in record["calls"][1:]), "两轮可见原文")
        docs.append((ref, text))
    return docs


def check_cases(data, docs):
    params = data["ir2"]["parameters"]
    cases = [p for p in params if p["source_type"] == "case"]
    doc = data["ir2"]["design_document"].replace("\\_", "_").replace("\\>", ">")
    for p in cases:
        name, ref = p["name"], p["source_ref"]
        value, token = TARGETS[name]
        quote = p["derivation"].removeprefix("文献候选，需核对适用条件：")
        require(value == p["value"] and p["unit"] == "mm" and token in quote, name)
        require(any(r == ref and quote in source for r, source in docs), "出处及连续原句")
        require(f"| {name} | {value} mm | {ref} |" in doc, "方案文献表")
        require(f"| {name} | 待确认 | 文献案例见上表 |" in doc, "待确认")
    return [p["name"] for p in cases]


def disposition(key, proposal, data):
    name, value = proposal["name"], str(proposal["value"])
    final = next(p for p in data["ir2"]["parameters"] if p["name"] == name)
    if final["source_ref"] == "IR1.objectives":
        return "已有明确输入"
    require(final["value"] is None and any(
        r["name"] == name and r["reason"] == "unverified"
        for r in data["ir2"]["parameter_reviews"]), "未核实项")
    if value in {"未明确", "未确认"}:
        return "文字占位"
    if value in {"λ/2", "l_1", "10°~20°"}:
        return "表达式、变量或范围"
    require(key == "grid" and name == "阵元间距" and value == "40"
            and "波长的一半" in proposal["quote"], "错配诊断")
    return "引文只有半波长，40 mm 对应直径"


def row(out, version, key, spec, reasons):
    path = out / f"{key}-{version}.json"
    data = read(path)
    a, b, calls = data["ir1"], data["ir2"], data["calls"]
    plan = read(out / f"{key}-plan.json")
    require(data["case"] == key and data["version"] == version, path.name)
    require(data["model"] == plan["digest"] and data["options"] ==
            dict(temperature=0, seed=20261222, num_ctx=12288), "模型和参数")
    require([c["phase"] for c in calls] == ["planning", "extract", "document"]
            and not any(c["error"] or c["reason"] != "stop" or c["input"] + c["max_tokens"] >= 12288
                        for c in calls), "调用链或窗口")
    require(calls[0] == plan["call"] and a["sub_queries"] == plan["plan"]["sub_queries"], "A1 计划")
    # Calls run by round. The trace groups follow-ups inside their original subqueries.
    trace = a["retrieval_trace"]
    attempts = [t["attempts"][i] for i in range(max(len(t["attempts"]) for t in trace))
                for t in trace if i < len(t["attempts"])]
    require([s["query"] for s in attempts] ==
            [q if isinstance(q, str) else q["query"] for q in data["queries"]], "查询顺序")
    if version.startswith(("scoped", "probe")):
        scoped_path = out / "scoped" / f"{key}.json"
        scoped = read(scoped_path)
        require(a == scoped["ir1"] and data["queries"] == scoped["queries"]
                and digest(out / f"{key}-plan.json") == scoped["plan_sha256"], "选库快照")
        if key != "probe":
            require(digest(scoped_path) == read(out / "scoped/manifest.json")["files"][key], key)
        require(all(s["level"] == "hybrid+graph" and s["document_count"] and s["graph_count"]
                    for s in attempts), "选库命中")
    else:
        require(all(s["level"] == "local" for s in attempts), "SDK 路径")
    if version in BASE:
        before = read(out / f"{key}-{BASE[version]}.json")
        require(same_ir1(before["ir1"]) == same_ir1(a) and calls[1] == before["calls"][1],
                "核验前后原文、抽参")
        require(all(calls[i] == before["calls"][i] for i in (1, 2)
                    if calls[i]["phase"] in data["reused"]), "调用复用")
        require(calls == read(out / f"{key}-{version.replace('delivery', 'final')}.json")["calls"],
                "文档整理不改变模型输出")
    else:
        require(all(data["code"]["agents.a2_scheme." + part] == digest(out / f"original-{part}.py.txt")
                    for part in ("agent", "evidence", "prompts")), "原始代码")
    docs = visible(data)
    cases = check_cases(data, docs)
    proposals = json.loads(calls[1]["answer"])
    if version == "scoped-old":
        for proposal in proposals:
            reasons.append([key, proposal["name"], proposal["value"], proposal.get("unit", ""),
                            disposition(key, proposal, data)])
    nfields = nphrases = ""
    if spec:
        nfields = sum(x == "ok" for x in fields(b["parameters"], spec["fields"], spec["aliases"]).values())
        nphrases = sum(bool(x) for x in phrases(calls[-1]["answer"], spec["rules"]))
    return dict(版本=version, 任务=key, 检索次数=len(attempts), 可见原文块次=len(docs),
                模型候选=len(proposals), 核实文献值=len(cases), 案例名="、".join(cases),
                审阅项=len(b.get("parameter_reviews", [])), 明示字段=nfields, 原始正文要点=nphrases,
                A2输入输出token=sum(c["input"]+c["output"] for c in calls[1:]),
                复用阶段="、".join(data.get("reused", [])), 回件SHA256=digest(path))


def csv_bytes(rows):
    stream = io.StringIO(newline="")
    csv.writer(stream).writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def verify(out):
    specs = read(DOC / "agent-paired-scope.json")["spec"]
    graph = sorted((out / "graph").glob("*.json"))
    lookups = [read(f) for f in graph]
    require(all(r["records"]["entities"] and r["sources"] and
                hashlib.sha256(r["query"].encode()).hexdigest() == path.stem
                for path, r in zip(graph, lookups)), "GraphRAG 原始查询")
    sdk_queries = {q for k in specs for v in ("summary", "sources")
                   for q in read(out/f"{k}-{v}.json")["queries"]}
    require(sdk_queries == {r["query"] for r in lookups}, "SDK 实际请求")
    coverage = read(out/"scoped/coverage.json")
    reasons, rows = [], []
    lines = ["# GraphRAG 文献参数采用对照", "", "2026-12-23 · 本地 Qwen3 8B 与 BGE-M3 · A1 需求解析至 A2 方案。", "",
             "计入文献参考值需同时满足三个条件。核验器能回切到抽参与写作共同可见的原文，参数表将它登记为案例，最终方案同时列出数值、单位、原文位置及待确认状态。",
             "明示字段沿用原 27 项检查。正文要点沿用 21 项关键词规则，直接检查模型原答，避免把程序补入的文献表计作生成提升。", ""]
    for ver, label in LABELS.items():
        if ver in ("scoped-old", "summary", "probe-old"):
            lines.extend([{"scoped-old":"## 真实会话自动选库 · 固定五题", "summary":"## 内置手册 GraphRAG Local Search · 同五题",
                           "probe-old":"## 已知资料的拖鱼缺项诊断 · 单列一题"}[ver], "",
                          "| 处理 | 检索次数 | 可见原文块次 | 模型候选 | 核实并列入方案的文献值 | 待核项 | 明示字段 | 正文要点 | A2 输入输出 token |",
                          "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"])
        subset = [row(out, ver, k, specs.get(k), reasons) for k in (["probe"] if ver.startswith("probe") else specs)]
        rows.extend(subset)
        def total(k):
            return sum(x[k] for x in subset)
        f = "—" if len(subset) == 1 else f"{total('明示字段')}/27"
        t = "—" if len(subset) == 1 else f"{total('原始正文要点')}/21"
        lines.append(f"| {label} | {total('检索次数')} | {total('可见原文块次')} | {total('模型候选')} | "
                     f"{total('核实文献值')} | {total('审阅项')} | {f} | {t} | {total('A2输入输出token'):,} |")
        if ver.endswith("delivery"):
            lines.append("")
    reuse = Counter(stage for item in rows if item["版本"] in BASE
                    for stage in item["复用阶段"].split("、") if stage)
    require(reuse == {"extract": 11, "document": 9}, "复用阶段")
    count = Counter(r[-1] for r in reasons)
    require(len(reasons) == 20 and sorted(count.values()) == [1, 3, 5, 11], "选库候选归因")
    clipped = sum(r["calls"]["reason"] == "length" for r in lookups)
    lines.extend([
        "## 原五题为何仍无新增值", "",
        f"两个业务库的 {coverage['indexed_docs']} 份资料有 {coverage['indexed_chunks']['count']} 块在可选范围内。"
        f"探测 {coverage['route_probes']} 次后，{coverage['lookups']} 次实际查询均有原文和图实体。未收录同名内置手册。"
        "五题的结果按已提取候选解释，未穷尽库内所有潜在证据。", "",
        *[f"- {label}共 {n} 项。" for label, n in count.items()], "",
        "例如模型把每倍频程的最少阵元数当作整阵数量。另一个案例中，40 mm 是用户给定的阵元直径，检索引文只给出了间距与半波长的关系。直接采用会混淆物理量。"
        "两版都保留了 31 个用户输入、4 个公式结果和 15 个未核实空值。适用范围、典型角度和设计说明仍可作文字依据。", "",
        "## 两类真实漏判", "",
        "- 内置手册的部件标题和尺寸分行。恢复 SDK Sources 后模型看到了原文，却只提取了重量上限、整阵数量和带公差的间距。新规则只读取同一文档和设备下的连续尺寸条目，补回水听器长度 80 mm，保留用户给定的 16 个阵元。来源为 text-unit-3。明示字段多过的一项来自消除空值别名，两版已有 750 mm。", 
        "- 拖鱼诊断是阅读资料后设计的定向测试。题面给定主体长度 1200 mm 和外径 200 mm，未给锥长。原文写首锥长和尾锥长，模型输出首锥长度与尾锥长度。旧核验漏判，新流程在同类案例句中核实 150 mm 和 100 mm。保留出处及适用条件待核标志。不能用这题推算平均成功率。", "",
        "### 为什么还要调整方案呈现", "",
        "首次接入部件匹配后，水听器 80 mm 已登记，但生成正文漏掉了这项。另一版正文把两项锥长填在采用值列中。最终由程序从核准原文的参数记录生成文献参考表和标准总体参数节，案例值单列，适用性仍待人工确认。", "",
        "下列数值仅用于核查本次程序交付。模型原答与整理后的方案都保存在本地。", "",
        "| 数据来源 | 已核对的案例 | 本次设计值 |", "| --- | --- | --- |",
        "| 内置手册 | 水听器长度 80 mm | 待确认 |", "| 会话选库单题 | 首锥长度 150 mm、尾锥长度 100 mm | 两项待确认 |", "",
        "## 复算范围", "",
        f"- Microsoft GraphRAG 3.2.0 Local Search 使用项目索引、项目提示及本地模型适配器。SDK 共有 {len(graph)} 个不同请求，摘要输出限 160 token，{clipped} 次触顶。两组共享相同请求的原始结果，补查差异来自 A1 反馈。仅用索引编号、原文内容和文献归属一致的 Sources 核验。", 
        "- 会话路径按项目实际规则限制在所选库内，用 BM25、向量和 Neo4j 检索。只读数据库，禁用外部重排与结果缓存。该路径不使用内置手册。探测请求未计入检索次数。原文块次按每题装包计数，同一块在不同任务中可重复出现。", 
        "- 每题固定规划。按供应商回件记录输入输出，温度 0，种子 20261222，上下文 12288。A2 token 是每组所有步骤的逻辑用量，包含复用，不能用作实际账单。同一对照内相同提示复用原答。三组共 11 个配对输入，11 次抽参及 9 次撰写直接复用，2 次撰写重新推理。中间版单独留存，最终文档表格用相同模型原答回放生成。", 
        "- 本次检查截至方案和参数表。生成文字可能仍混入未登记的尺寸、设备名或构型。正文要点只检查关键词，未做全文正确性、人工签批、CAD 或整站验收。", "",
        "[逐任务 CSV](GraphRAG文献参数采用对照.csv) · [自动选库候选去向](GraphRAG候选去向.csv) · [离线复算脚本](../../py-engine/agent_eval/graph_report.py)", "",
        "在 py-engine 下运行 `python -B -X utf8 -m agent_eval.graph_report`。从 output/agent-graphrag 读取冻结回件，无需模型、数据库或网络。"
        "原始正文、索引来源及模型回件保留在本机。计分依赖 docs/reviews/agent-paired-scope.json 中的原有规则。", "",
        "SDK 检索回件 SHA-256 汇总为 `" + hashlib.sha256("".join(digest(p) for p in graph).encode()).hexdigest() + "`。", "",
    ])
    files = {DOC/f"{STEM}.md": "\n".join(lines).encode("utf8"),
             DOC/f"{STEM}.csv": csv_bytes([list(rows[0]), *[list(r.values()) for r in rows]]),
             DOC/"GraphRAG候选去向.csv": csv_bytes([["任务","参数","候选","单位","处理原因"], *reasons])}
    # Keep full generated prose local alongside the corresponding frozen records.
    for key, old, new in [("array", "sources", "updated-delivery"), ("probe", "probe-old", "probe-delivery")]:
        parts = ["# " + ("拖鱼诊断题" if key == "probe" else "内置手册水听器题") + " · 方案对照",
                 "", "> 评测回放，含未经审批的模型文字。请区分文献案例参考与本次设计取值。", ""]
        for v, title in ((old, "优化前"), (new, "优化后")):
            record = read(out / f"{key}-{v}.json")
            body = record["ir2"]["design_document"]
            parts.extend(["---", "", "## " + title, "", body, ""])
        files[out / f"{key}-comparison.md"] = "\n".join(parts).encode("utf8")
    for path, value in files.items():
        if path.exists():
            require(path.read_bytes() == value, path.name)
    for path, value in files.items():
        if not path.exists():
            with path.open("xb") as handle:
                handle.write(value)
    print("\n".join(line for line in lines if any(line.startswith("| " + s + " |") for s in LABELS.values())))
    print(f"{len(rows)} records, {len(reasons)} scoped proposals. Verified.")


if __name__ == "__main__":
    verify(ROOT/"output/agent-graphrag")
