"""从既有脱敏评分生成面试用对比表，无模型、数据库、容器依赖。

示例（工程根目录）
  python -B -X utf8 scripts/agent_history.py
  python -B -X utf8 scripts/agent_history.py --name 任务约束 --run agent-paired-next
可重复传入 --name 与 --run，按次序形成新列。每次用最后一个名称作为文件后缀。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py-engine"))
from agent_eval.metrics import score

REVIEWS = ROOT / "docs" / "reviews"
BASE = REVIEWS / "agent-eval-results.json"
TASKS = {"array": "拖曳线列阵", "towfish": "侧扫拖鱼", "seal": "湿端检修",
         "dual": "左右舷阵板", "grid": "平面基阵"}
CAD = {"gen-son": "浮标", "gen-tda": "平面基阵", "gen-tow": "湿端拖曳体"}
OLD = ("12 月 18 日版", "首轮优化")
NA = "未测"


def check(data, ref, side):
    """允许仅复测五条方案，但不可缩减其中任一任务的分母。"""
    rows, points = data["outputs"][side], data["scores"][side]
    if set(rows) not in (set(TASKS), set(TASKS) | set(CAD)) or points.keys() != rows.keys():
        raise ValueError("要求 5 条完整方案任务，CAD 可选且须全组实测")
    for key in ("revision", "inputs", "model", "digest", "options", "limits"):
        if data["run"][key] != ref["run"][key]:
            raise ValueError(f"运行口径不同，请单列对照（{key}）")
    if data["briefs"] != ref["briefs"]:
        raise ValueError("原始需求不一致")
    if set(CAD) <= rows.keys() and data["run"]["image"] != ref["run"]["image"]:
        raise ValueError("CAD 镜像不同")
    for key, row in rows.items():
        spec = ref["spec"][key]
        if data["spec"][key] != spec:
            raise ValueError(f"{key} 的判据发生变化")
        calls = row["calls"]
        expected = ["cad"] if key in CAD else ["planning", "extract", "document"]
        if key in TASKS and not row["generated"] and len(calls) == 2:
            expected.pop()
        if [c["phase"] for c in calls] != expected or any(
            c["reason"] not in {"stop", "length"}
            or c["input"] + c["max_tokens"] > ref["run"]["options"]["num_ctx"]
            or c["max_tokens"] > ref["run"]["limits"][c["phase"]] for c in calls
        ):
            raise ValueError(f"{key} 的调用记录不完整或超限")
        if score(spec, row) != points[key]:
            raise ValueError(f"{key} 的分数与逐项复算不符")
    if "controlled" in data:
        def criteria(x):
            return sorted((r["stage"], r["case"], r["criterion"]) for r in x["controlled"]["rows"])
        if criteria(data) != criteria(ref):
            raise ValueError("受控回放用例不同")


def ratio(n, d):
    return f"{n}/{d}（{n/d:.2%}）" if d else "无分母"


def column(data, side):
    spec = data["spec"]
    points = data["scores"][side]
    raw = data["outputs"][side]
    tasks = [points[k] for k in TASKS]
    count = lambda metric: sum(t[metric] for t in tasks)
    total = lambda metric: sum(len(spec[k][metric]) for k in TASKS)
    result = {}
    group = "真实模型业务效果"
    result[group] = {
        "用户明示参数严格命中": ratio(count("fields"), total("fields")),
        "所有明示参数命中的任务": ratio(count("all_fields"), len(tasks)),
        "正文文字要点覆盖": ratio(count("phrases"), total("rules")),
        "所有要点出现的任务": ratio(count("all_phrases"), len(tasks)),
        "生成文档且未降级": ratio(count("document"), len(tasks)),
        "输入 token": count("tokens_in"),
        "输出 token": count("tokens_out"),
        "合计 token": count("tokens_in") + count("tokens_out"),
        "触及输出上限的调用": ratio(count("truncated"), count("model_calls")),
        "模型调用次数": count("model_calls"),
        "检索查询次数": count("queries"),
        "待核记录数": sum(raw[k]["pending"] for k in TASKS),
        "引用标记在请求中可见": ratio(sum(raw[k]["refs_in_prompt"] for k in TASKS),
                                         sum(raw[k]["unique_refs"] for k in TASKS)),
    }
    for key, label in TASKS.items():
        pt, item = points[key], raw[key]
        result[f"{label} · {key}"] = {
            "明示参数": ratio(pt["fields"], len(spec[key]["fields"])),
            "正文要点": ratio(pt["phrases"], len(spec[key]["rules"])),
            "A1 设备类型": item["device"] or "未识别",
            "A2 文档标题": (item["title"] or "").lstrip("# ") or "无标题",
            "待核记录数": item["pending"],
            "可见标记数 / 文档标记数": f"{item['refs_in_prompt']} / {item['unique_refs']}",
            "输入 / 输出 token": f"{pt['tokens_in']} / {pt['tokens_out']}",
        }
    if "controlled" in data:
        control = data["controlled"]
        rows = {x["case"]: x[side] for x in control["rows"]}
        risk = [rows[k] for k in ("cross_field", "conflict", "bound")]
        result["受控行为回放"] = {
            "满足判据的任务": ratio(sum(r["ok"] for r in rows.values()), len(rows)),
            "图线索场景原文找齐": ratio(rows["graph"]["originals"], 4),
            "图线索场景查询次数": rows["graph"]["queries"],
            "空库场景逐项提示": ratio(rows["empty"]["flagged"], 4),
            "空库场景查询次数": rows["empty"]["queries"],
            "风险值误采且参与计算": ratio(sum(r["adopted"] > 0 and r["formulas"] > 0 for r in risk), len(risk)),
            "正确登记有出处的 20 mm": "是" if rows["verified"]["ok"] else "否",
            "长文单次用户消息最大字符数": rows["long"]["max_user_chars"],
        }
        if "text_memory" in control:
            tail = control["text_memory"][side]
            result["受控行为回放"].update({
                "长回执非数值要求到达文档请求": ratio(sum(tail[k] for k in ("brief", "detail", "scope")), 3),
                "不可见的 99 mm 被采纳": "是" if tail["adopted"] else "否",
            })
    if set(CAD) <= raw.keys():
        shape = [points[k] for k in CAD]
        bounds = [t["bounds"] for t in shape if "bounds" in t]
        tab = result["独立 CAD 生成与测量"] = {
            "首轮输入 token": sum(t["tokens_in"] for t in shape),
            "首轮输出 token": sum(t["tokens_out"] for t in shape),
            "STEP 重读有效": ratio(sum(t["step"] for t in shape), len(shape)),
            "三轴外包尺寸通过": ratio(sum(bounds), len(bounds)),
        }
        for key, label in CAD.items():
            geometry = raw[key]["geometry"]
            if geometry["ok"]:
                dims = " × ".join(f"{v:g}" for v in geometry["bbox"])
                state = {True:"连通", False:"未连通", None:"未判连通"}[geometry["connected"]]
                tab[label] = f"{dims} mm，{state}"
            else:
                tab[label] = geometry["error"]
        if "repairs" in data:
            fixes = [r for r in data["repairs"] if r["side"] == side]
            failed = {k for k in CAD if not points[k]["step"]}
            if {r["case"] for r in fixes} != failed or len(fixes) != len(failed):
                raise ValueError("首修场景与首轮失败清单不符")
            tab["首修恢复"] = ratio(sum(f["geometry"]["ok"] for f in fixes), len(fixes))
    if "prompts" in data:
        rows = {r["case"]: r[side] for r in data["prompts"]["rows"]}
        first_fix = [rows[k.replace("gen-", "fix-")] for k in CAD]
        result["受控 CAD 请求回放"] = {
            "首修完整参数行": ratio(sum(r["完整参数行"] for r in first_fix), 20),
            "首修完整正文": ratio(sum(r["正文完整"] for r in first_fix), 3),
            "长范例输入估算（32K 窗口）": rows["gen-tow-ref"]["输入估算"],
        }
    return result


def display(value):
    return f"{value:,}" if isinstance(value, int) else " ".join(str(value).split())


def spreadsheet(value):
    text = display(value)
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def markdown(value):
    return (display(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("\\", "\\\\").replace("|", "\\|").replace("[", "\\[").replace("]", "\\]"))


def render(sources):
    """首列对照与次列均取自同一份既有归档。后续每列读取一份 result.json。"""
    columns = {}
    extra, replays = {}, []
    for label, path, side in sources:
        if label in columns or not re.fullmatch(r"[\w][\w .-]{0,39}", label) or label.endswith((".", " ")):
            raise ValueError("版本名重复或含不受支持的字符")
        payload = path.read_bytes()
        data = json.loads(payload)
        if not columns:
            ref = data
        check(data, ref, side)
        col = columns[label] = column(data, side)
        frozen = data["run"].get("mode") == "A1 frozen, A2 live"
        rows = [data["outputs"][side][key] for key in TASKS]
        if frozen:
            replays.append(label)
            original = ref["outputs"]["after"]
            if data["run"]["fixed"] != {k: original[k]["raw_sha256"] for k in TASKS} or any(
                    data["outputs"][side][k]["calls"][0] != original[k]["calls"][0] for k in TASKS):
                raise ValueError("冻结的 A1 输入与首轮记录不符")
        calls = [c for row in rows for c in row["calls"] if c["phase"] != "planning"]
        extra[label] = {
            "运行方式": "复用首轮 A1，实测 A2" if frozen else "实测 A1 和 A2",
            "标题含 A1 设备全名": ratio(sum(bool(r["generated"] and r["device"]
                                                and r["device"] in r["title"]) for r in rows), len(rows)),
            "抽参触及输出上限": ratio(sum(c["phase"] == "extract" and c["reason"] == "length"
                                        for c in calls), len(rows)),
            "实际 A2 调用次数": len(calls),
            "实际 A2 输入 token": sum(c["input"] for c in calls),
            "实际 A2 输出 token": sum(c["output"] for c in calls),
            "实际 A2 合计 token": sum(c["input"] + c["output"] for c in calls),
        }
        if all("formula_reviews" in r and "conflict_reviews" in r for r in rows):
            extra[label].update({"待核中涉及公式输入": sum(r["formula_reviews"] for r in rows),
                                 "待核中有取值冲突": sum(r["conflict_reviews"] for r in rows)})
        # 归档后仍显示数据最初的版本路径，保证表格可按字节复算。
        original = (path.stem + "/result.json" if path.parent == REVIEWS and path.name.startswith("agent-paired-")
                    else path.parent.name + "/" + path.name)
        col["记录来源"] = {"文件": original, "取值列": side,
                          "SHA-256": hashlib.sha256(payload).hexdigest()}

    if replays:
        for label, info in extra.items():
            columns[label]["真实模型业务效果"].update(info)
    groups = list(dict.fromkeys(g for col in columns.values() for g in col))
    groups.remove("记录来源")
    out = io.StringIO(newline="")
    sheet = csv.writer(out)
    sheet.writerow(["评测分组", "指标", *columns])
    doc = [
        "# Agent 业务效果对比", "",
        "以下数值由脱敏快照逐题复算。真实模型为同一份本地 Qwen3-8B，固定拖曳阵手册和 BM25。"
        "每条需求每版各运行一次。五条方案中两条来自既有验收，三条为构造需求。", "",
        "**读表要点**　先看逐项命中，再看整题全对和待核量。拖鱼一题占 13/27 个参数。"
        "文字覆盖按关键词判断，不能替代设备、工况和结构核对。标题和设备类型供逐题检查。", "",
        "引用按题去重，只核对标记是否出现在文档请求中。旧版尚无独立待核字段，记录为 0 不能解释为无需人工。"
        "未测不计零。无分母表示没有可供统计的条目。", "",
    ]
    if replays:
        doc.extend(["**复测范围**　" + "、".join(replays) + " 固定首轮的需求解析和检索材料，只重新运行 A2。"
                    "总量行沿用一次 A1 成本，比较实际新调用请看 A2 行。降级少调一次写作，不能算节省。"
                    "标题仅查首行是否包含解析出的设备名称，降级按未命中计。它与待核量均为诊断项。"
                    "受控回放的历史对照始终为 12 月 18 日版。", ""])
    for group in groups + ["记录来源"]:
        if group == "受控行为回放":
            doc.extend(["固定模型回复和工具行为，检查已知风险场景。通过比例不能外推到线上。", ""])
        if group == "独立 CAD 生成与测量":
            doc.extend(["单独测三份固定设计，无模板。仅两份设有外包尺寸参照，各轴误差容许 1 mm。"
                        "连通性按实体重叠判据报告。首修只反馈错误类别。", ""])
        if group == "受控 CAD 请求回放":
            doc.extend(["使用固定脚本与异常。输入估算按 UTF-8 字节加包装计算，与模型实际 token 分开。", ""])
        doc.extend([f"## {group}", "", "| 指标 | " + " | ".join(columns) + " |",
                    "|---|" + "---|" * len(columns)])
        labels = dict.fromkeys(k for col in columns.values() for k in col.get(group, {}))
        for label in labels:
            values = [col.get(group, {}).get(label, NA) for col in columns.values()]
            sheet.writerow([group, label, *map(spreadsheet, values)])
            doc.append("| " + " | ".join(map(markdown, [label, *values])) + " |")
        doc.append("")
    return {"md": "\n".join(doc).encode("utf8"), "csv": out.getvalue().encode("utf-8-sig")}


def publish(folder, name, documents):
    """同内容重复运行无副作用。先同时检查两个目标，再独占创建缺失文件。"""
    files = {folder / f"Agent业务效果对比_{name}.{ext}": raw for ext, raw in documents.items()}
    for path, raw in files.items():
        if path.exists() and path.read_bytes() != raw:
            raise FileExistsError(f"{path.name} 已留存，请换用新的版本名")
    for path, raw in files.items():
        if not path.exists():
            with path.open("xb") as out:
                out.write(raw)
    return list(files)


def run_path(run):
    if not re.fullmatch(r"agent-paired-[\w.-]+", run):
        raise ValueError("--run 应为 output 下以 agent-paired- 开头的目录名")
    root = (ROOT / "output").resolve()
    path = (root / run / "result.json").resolve()
    if path.parent.parent != root:
        raise ValueError("输入须在 output 的直属目录中")
    return path


def history_source(name):
    """原始目录在场时核对去全文记录，归档迁移后也能独立复算。"""
    live = run_path(name)
    archive = REVIEWS / f"{name}.json"
    if not archive.is_file():
        return live
    if live.exists():
        if live.read_bytes() != archive.read_bytes():
            raise ValueError(f"{name} 的本地结果与留档不符")
        return live
    return archive


def archive_run(directory):
    """先验分，再留存去掉全文和提示的快照。不同版本各留一份。"""
    path = directory / "result.json"
    label = directory.name.removeprefix("agent-paired-")
    if path != run_path(directory.name):
        raise ValueError("运行目录不在 output 下")
    sources = [(OLD[0], BASE, "before"), (OLD[1], BASE, "after"), (label, path, "after")]
    snapshots = render(sources)
    # 保留精确字节，以便凭导出表中的摘要核对归档。
    archive = REVIEWS / f"{directory.name}.json"
    content = path.read_bytes()
    if archive.exists():
        if archive.read_bytes() != content:
            raise FileExistsError(f"{archive} 已有不同记录，请改用新版本名")
    else:
        with archive.open("xb") as file:
            file.write(content)
    return publish(REVIEWS, label, snapshots)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", action="append", default=[], help="列名，最后一列也作为文件后缀")
    parser.add_argument("--run", action="append", default=[], help="如 agent-paired-next")
    args = parser.parse_args()
    if len(args.name) != len(args.run):
        parser.error("--name 与 --run 必须成对")
    try:
        sources = [(OLD[0], BASE, "before"), (OLD[1], BASE, "after")]
        sources.extend((name, history_source(run), "after") for name, run in zip(args.name, args.run))
        tables = render(sources)
        for path in publish(REVIEWS, sources[-1][0], tables):
            print(path)
    except (KeyError, TypeError, OSError, ValueError) as exc:
        parser.error(f"未生成新对照表。{exc}")


if __name__ == "__main__":
    main()
