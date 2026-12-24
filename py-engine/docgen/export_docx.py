# -*- coding: utf-8 -*-
"""军标格式 Word 导出（T11.5，P2-11）：IR2 设计文档 + 参数表 + 溯源依据 + 校验结论。

结构按总体设计 §5.2 排版约定：封面 → 设计文档正文（IR2.design_document，Markdown
轻量渲染：标题/表格/段落）→ 参数表（来源分类列）→ 溯源依据（结合来源类别与原始引用分组）
→ 校验结论（overall/CSR/issue 分级）。

如实标注（A-16）：内置程序化模板（黑体标题/宋体正文/表格样式），**非授权军标正式
模板**；`DOCX_TEMPLATE_PATH` 指向 .docx 模板文件时以其样式为底覆挂（占位替换留待
正式模板到位后按需扩展）。
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import re
from typing import Any

SOURCE_TYPE_LABEL = {
    "formula": "公式计算",
    "case": "案例",
    "standard": "军标",
    "estimated": "约束内提议",
}
SEVERITY_LABEL = {"error": "错误", "warning": "警告", "info": "提示", "unverified": "未验证"}


# IR2 的四分类把需求、人工修订和测量也编码为 estimated，导出时保留原引用。
_SOURCE_REF_LABEL = {
    "IR1.objectives": "需求输入",
    "IR1.inferred": "需求推断",
    "E1/manual": "人工修订",
    "E1/geometry": "几何实测",
}


def _source_label(param: dict[str, Any]) -> str:
    source = str(param.get("source_type") or "")
    if source == "estimated":
        ref = str(param.get("source_ref") or "")
        if ref == "A2/llm-proposal" and param.get("value") is None:
            return "待补充或核实"
        if ref in _SOURCE_REF_LABEL:
            return _SOURCE_REF_LABEL[ref]
    return SOURCE_TYPE_LABEL.get(source, source or "来源未记录")


def _docx():
    import docx  # python-docx（requirements 既有，T3.1 文档解析同款）

    return docx


def _set_base_styles(doc: Any) -> None:
    from docx.shared import Pt

    for name, size in (("Normal", 10.5), ("Title", 22), ("Heading 1", 16), ("Heading 2", 14), ("Heading 3", 12)):
        try:
            st = doc.styles[name]
            st.font.size = Pt(size)
            st.font.name = "宋体" if name == "Normal" else "黑体"
        except KeyError:
            continue


def _format_table(doc: Any, table: Any, weights: tuple[int, ...], *, cover: bool = False) -> None:
    """按可用页宽分配表格。同步写入列网格与单元格宽度，供 Word 和 LibreOffice 读取。"""
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.shared import Emu, Pt

    page = doc.sections[-1]
    width = page.page_width - page.left_margin - page.right_margin
    widths = [Emu(round(width * weight / sum(weights))) for weight in weights]
    table.autofit = False
    for column, size in zip(table.columns, widths):
        column.width = size
    for index, row in enumerate(table.rows):
        props = row._tr.get_or_add_trPr()
        props.append(OxmlElement("w:cantSplit"))
        if not index and not cover:
            props.append(OxmlElement("w:tblHeader"))
        for cell, size in zip(row.cells, widths):
            cell.width = size
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            for paragraph in cell.paragraphs:
                fmt = paragraph.paragraph_format
                fmt.space_before = fmt.space_after = Pt(4 if cover else 1.5)
                fmt.line_spacing = 1.0
                fmt.keep_with_next = not index and not cover
                for run in paragraph.runs:
                    run.font.size = Pt(10.5 if cover else 9)


_DEMO_STANDARD = re.compile(r"DEMO-(?:STD|BATCH)-|【演示】|演示标准", re.I)
_DEMO_NOTICE = "演示标准仅用于流程验证，校验结果不作为正式合规证明。"


def _uses_demo_standard(ir2: dict[str, Any] | None, ir4: dict[str, Any] | None) -> bool:
    # 只依据本次快照中的实际引用判断，不根据当前知识库、会话标题或用户需求猜测。
    refs = [str(p.get("source_ref") or "") for p in (ir2 or {}).get("parameters") or []
            if p.get("source_type") == "standard"]
    refs += [str(i.get("message") or "") for i in (ir4 or {}).get("issues") or []
             if str(i.get("constraint_id", "")).startswith("CHK-STD")]
    return any(_DEMO_STANDARD.search(ref) for ref in refs)


def _add_cover(doc: Any, title: str, meta: list[tuple[str, str]]) -> None:
    doc.add_heading(title, level=0)
    table = doc.add_table(rows=len(meta), cols=2)
    table.style = "Light Grid Accent 1"
    for i, (k, v) in enumerate(meta):
        table.cell(i, 0).text = k
        table.cell(i, 1).text = v
    _format_table(doc, table, (22, 78), cover=True)
    doc.add_page_break()


_MD_TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")


def _add_markdown_body(doc: Any, markdown: str) -> None:
    """轻量 Markdown 渲染：#/##/### → 标题；|表格| → docx 表；其余 → 段落。

    不追求完整 MD 语义（代码块/嵌套列表按段落如实呈现）——正文素材由 A2 生成，
    结构相对规整（A-16：渲染保真度如实记录）。
    """
    lines = (markdown or "").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        m = _MD_TABLE_ROW.match(line)
        if m and i + 1 < len(lines) and set(lines[i + 1].replace("|", "").replace(" ", "")) <= {"-", ":"} \
                and lines[i + 1].strip().startswith("|"):
            header = [c.strip() for c in m.group(1).split("|")]
            rows: list[list[str]] = [header]
            j = i + 2
            while j < len(lines):
                m2 = _MD_TABLE_ROW.match(lines[j])
                if not m2:
                    break
                rows.append([c.strip() for c in m2.group(1).split("|")])
                j += 1
            table = doc.add_table(rows=len(rows), cols=len(header))
            table.style = "Light Grid Accent 1"
            for r, row in enumerate(rows):
                for c, cell in enumerate(row[: len(header)]):
                    table.cell(r, c).text = cell
            weights = tuple(1 if name in ("单位", "数量", "数值", "序号") else
                            4 if any(k in name for k in ("说明", "依据", "描述", "备注")) else 2
                            for name in header)
            _format_table(doc, table, weights)
            i = j
            continue
        if stripped.startswith("### "):
            doc.add_heading(stripped[4:], level=3)
        elif stripped.startswith("## "):
            doc.add_heading(stripped[3:], level=2)
        elif stripped.startswith("# "):
            doc.add_heading(stripped[2:], level=1)
        else:
            doc.add_paragraph(stripped)
        i += 1


def _towfish_inputs(ir3: dict[str, Any] | None) -> dict[str, float] | None:
    """仅读取配方执行器冻结的 JSON 参数，不执行脚本，也不读取示例默认值。"""
    ref = (ir3 or {}).get("reference_used") or {}
    if ref.get("file") != "towfish_recipe.py" or ref.get("generation_source") != "deterministic_recipe":
        return None
    script = (ir3 or {}).get("cadquery_script") or ""
    match = re.search(r"(?m)^_params = _json\.loads\(_base64\.b64decode\('([A-Za-z0-9+/=]+)'\)", script)
    if not match or len(match[1]) > 16384:
        return None
    keys = ("body_radius", "body_length", "nose_cone_length", "nose_tip_radius",
            "tail_cone_length", "tail_tip_radius", "fin_chord", "fin_half_span",
            "fin_thickness", "ring_outer_radius", "ring_inner_radius", "ring_width", "ring_embed_length")
    try:
        decoded = json.loads(base64.b64decode(match[1], validate=True))
        if not isinstance(decoded, dict):
            return None
        params = {key: float(decoded[key]) for key in keys}
        return params if all(math.isfinite(n) and n > 0 for n in params.values()) else None
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def _add_towfish_design(doc: Any, g: dict[str, float]) -> None:
    """用本版建模输入描述几何，防止方案草稿的坐标与半径/直径混用。"""
    body, fore, aft = g["body_length"], g["nose_cone_length"], g["tail_cone_length"]
    doc.add_heading("侧扫声呐拖鱼外形与尺寸", level=2)
    doc.add_paragraph(
        f"拖鱼由首锥、耐压段、尾锥、稳定翼和拖曳环组成。按本版建模参数，"
        f"主轴沿 X 轴，首端朝 +X，耐压段与尾锥的连接面为 X = 0。"
        f"三段主体总长 {fore + body + aft:g} mm，主体外径 {2*g['body_radius']:g} mm。")
    doc.add_paragraph("下表取自本版 CAD 建模输入，单位为 mm。实际几何核对结果见校验结论。"
                      "电子舱内部布局、换能器阵和制造细节仍需另行设计。原始方案草稿保存在会话中。")
    rows = [
        ("部件", "轴向尺寸或位置", "截面与外形"),
        ("首锥", f"X 从 {body:g} 到 {body+fore:g}，长 {fore:g}",
         f"小端半径 {g['nose_tip_radius']:g}，小端外径 {2*g['nose_tip_radius']:g}"),
        ("耐压段", f"X 从 0 到 {body:g}，长 {body:g}",
         f"半径 {g['body_radius']:g}，外径 {2*g['body_radius']:g}"),
        ("尾锥", f"X 从 {-aft:g} 到 0，长 {aft:g}",
         f"小端半径 {g['tail_tip_radius']:g}，小端外径 {2*g['tail_tip_radius']:g}"),
        ("稳定翼", f"弦长 {g['fin_chord']:g}",
         f"单侧翼展 {g['fin_half_span']:g}，翼厚 {g['fin_thickness']:g}"),
        ("拖曳环", f"宽度 {g['ring_width']:g}，嵌入段长 {g['ring_embed_length']:g}",
         f"外径 {2*g['ring_outer_radius']:g}，内径 {2*g['ring_inner_radius']:g}"),
    ]
    table = doc.add_table(rows=len(rows), cols=3)
    table.style = "Light Grid Accent 1"
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    _format_table(doc, table, (28, 68, 78))


def _add_param_table(doc: Any, params: list[dict[str, Any]]) -> None:
    doc.add_heading("参数表", level=1)
    if not params:
        doc.add_paragraph("（无登记参数）")
        return
    table = doc.add_table(rows=len(params) + 1, cols=7)
    table.style = "Light Grid Accent 1"
    from solver.parameter_policy import LABELS, states
    flags = states(params)
    headers = ["参数ID", "名称", "数值", "单位", "来源分类", "来源依据", "使用状态"]
    for c, h in enumerate(headers):
        table.cell(0, c).text = h
    for r, p in enumerate(params, 1):
        values = [str(p.get("id") or ""), str(p.get("name") or ""), "" if p.get("value") is None else str(p["value"]),
                  str(p.get("unit") or ""), _source_label(p),
                  str(p.get("source_ref") or ""), LABELS[flags[r-1]]]
        for c, v in enumerate(values):
            table.cell(r, c).text = v
    _format_table(doc, table, (19, 35, 18, 15, 21, 46, 20))


def _add_trace_chapter(doc: Any, params: list[dict[str, Any]]) -> None:
    doc.add_heading("溯源依据", level=1)
    groups: dict[str, list[dict[str, Any]]] = {}
    for p in params or []:
        groups.setdefault(_source_label(p), []).append(p)
    if not groups:
        doc.add_paragraph("（无登记参数，无溯源项）")
        return
    for label, items in groups.items():
        doc.add_heading(f"{label}（{len(items)} 项）", level=2)
        for p in items:
            value = "待核实" if p.get("value") is None else f"{p['value']} {p.get('unit') or ''}".strip()
            confidence = p.get("confidence")
            doc.add_paragraph(
                f"{p.get('name')}（{p.get('id')}）= {value} —— "
                f"依据：{p.get('source_ref') or '—'}；置信度：{confidence if confidence is not None else '未登记'}",
                style="List Bullet",
            )
            derivation = str(p.get("derivation") or "").strip()
            if derivation:
                doc.add_paragraph(f"计算/引用说明：{derivation}")


def _add_validation_chapter(doc: Any, ir4: dict[str, Any] | None) -> None:
    doc.add_heading("校验结论", level=1).paragraph_format.page_break_before = True
    if not ir4:
        doc.add_paragraph("IR4 校验报告尚未生成（如实说明）。")
        return
    overall = str(ir4.get("overall") or "unknown")
    overall_text = {"pass": "通过", "fail": "未通过",
                    "incomplete": "不完整（存在应检未检项）"}.get(overall, overall)
    doc.add_paragraph(f"总体结论：{overall_text}")
    csr = ir4.get("csr")
    if csr is not None:
        doc.add_paragraph(f"已检约束满足率（CSR）：{csr} / 100")
    coverage = ir4.get("coverage")
    if coverage:
        ratio = coverage.get("ratio")
        ratio_text = "—" if ratio is None else f"{ratio}%"
        recipe_scope = any(i.get("constraint_id") == "CHK-RECIPE-COVERAGE" for i in ir4.get("issues", []))
        scope = ("拖鱼配方必需尺寸均计入分母，未能测量的尺寸仍需复核" if recipe_scope
                 else "仅统计适用的公式、规则和已关联的几何检查，未关联的尺寸另列")
        doc.add_paragraph(f"验证覆盖率：{ratio_text}"
                          f"（已检 {coverage.get('checked', 0)} / 适用必检 {coverage.get('applicable', 0)} 项；"
                          f"{scope}）")
    issues = ir4.get("issues") or []
    if not issues:
        doc.add_paragraph("无校验问题项。")
        return
    table = doc.add_table(rows=len(issues) + 1, cols=4)
    table.style = "Light Grid Accent 1"
    for c, h in enumerate(["约束ID", "级别", "说明", "建议"]):
        table.cell(0, c).text = h
    for r, it in enumerate(issues, 1):
        sev = str(it.get("severity") or "")
        values = [str(it.get("constraint_id") or ""), SEVERITY_LABEL.get(sev, sev),
                  str(it.get("message") or "—"), str(it.get("suggestion") or "—")]
        for c, v in enumerate(values):
            table.cell(r, c).text = v
    _format_table(doc, table, (36, 16, 95, 27))


def _add_combo_chapter(doc: Any, combo: dict[str, Any]) -> None:
    """「批准版本组合」章（T15.6/C-1，ADR-014 §5）：版本清单 + 批准政策（未决项/人工例外）。

    gate2 批准 ≠ 几何全合格 的语义由文档本身承载：incomplete 放行显性列未决项，
    fail 批准显性声明人工例外理由。
    """
    doc.add_page_break()
    doc.add_heading("批准版本组合", level=1)
    doc.add_paragraph("本章所列版本均取自审阅批准时的记录。批准用于锁定交付版本，仍需复核下列未决项。")
    combo_map = combo.get("snapshot_combo") or {}
    rows = [(t, combo_map.get(t) or {}) for t in ("IR2", "IR3", "IR4")]
    table = doc.add_table(rows=len(rows) + 1, cols=4)
    table.style = "Light Grid Accent 1"
    for c, h in enumerate(["快照", "版本", "快照ID", "内容哈希（sha256 前 16 位）"]):
        table.cell(0, c).text = h
    for r, (ir_type, entry) in enumerate(rows, 1):
        sha = str(entry.get("content_sha256") or "")
        values = [ir_type, f"v{entry.get('version') or '—'}",
                  str(entry.get("snapshot_id") or "—"), (sha[:16] + "…") if sha else "—"]
        for c, v in enumerate(values):
            table.cell(r, c).text = v

    _format_table(doc, table, (20, 16, 80, 58))
    policy = combo.get("combo_policy") or {}
    notes = combo.get("annotations")
    if isinstance(notes, dict):
        notes = notes.get("annotations")
    if isinstance(notes, str):
        notes = [notes]
    if isinstance(notes, list):
        for note in notes:
            if isinstance(note, str) and note.strip():
                doc.add_paragraph("审阅备注：" + note.strip())
    doc.add_heading("批准状态与待复核事项", level=2)
    overall = str(policy.get("ir4_overall") or "unknown")
    overall_text = {"pass": "通过", "fail": "未通过（批准携带人工例外，见下）",
                    "incomplete": "不完整（存在应检未检项，见未决项）"}.get(overall, overall)
    doc.add_paragraph(f"批准时 IR4 总体结论：{overall_text}")
    exception = policy.get("exception")
    if isinstance(exception, dict) and exception.get("granted"):
        doc.add_paragraph(f"人工例外：已授予 —— {exception.get('reason') or '（未记录理由）'}")
    unresolved = policy.get("unresolved") or []
    counts = {}
    for item in unresolved:
        source = item.get("source") if isinstance(item, dict) else None
        label = {"IR1": "需求待补充", "IR4": "校验待复核"}.get(source, "其他")
        counts[label] = counts.get(label, 0) + 1
    detail = "，".join(f"{label} {count} 条" for label, count in counts.items())
    if unresolved:
        doc.add_paragraph(f"未决项共 {len(unresolved)} 条，其中{detail}。")
    if unresolved:
        for item in unresolved:
            if isinstance(item, dict):
                source = item.get("source")
                label = {"IR1": "需求待补充", "IR4": "校验待复核"}.get(source, str(source))
                doc.add_paragraph(f"{label} · {item.get('ref')}", style="List Bullet")
            else:
                doc.add_paragraph(str(item), style="List Bullet")
    else:
        doc.add_paragraph("无未决项。")
    doc.add_paragraph(f"批准记录：{combo.get('record_id') or '—'}"
                      f"（{combo.get('decided_at') or '—'}）")


def export_session_docx(session: dict[str, Any], ir2: dict[str, Any] | None,
                        ir3: dict[str, Any] | None, ir4: dict[str, Any] | None,
                        ir2_version: int, combo: dict[str, Any] | None = None) -> bytes:
    """会话交付文档 → docx 字节流。素材缺失各章如实标注，不造假。

    T15.6/C-1 双口径：combo=None → 工作稿（未冻结组合，数据取当前 latest，封面如实标注）；
    combo 给定 → 正式批准版（封面标注 + 文末「批准版本组合」章）。
    """
    docx = _docx()
    template_path = os.environ.get("DOCX_TEMPLATE_PATH", "")
    if template_path and os.path.exists(template_path):
        doc = docx.Document(template_path)
    else:
        from docx.shared import Mm, Pt

        doc = docx.Document()
        page = doc.sections[-1]
        page.page_width, page.page_height = Mm(210), Mm(297)
        page.top_margin = page.bottom_margin = Mm(19)
        page.left_margin = page.right_margin = Mm(18)
        doc.styles["Normal"].paragraph_format.space_after = Pt(4)
    _set_base_styles(doc)

    title = str(session.get("title") or "声呐装备设计方案")
    cover_meta = [
        ("项目", str(session.get("project_name") or "—")),
        ("会话ID", str(session.get("id") or "")),
        ("IR2 版本", f"v{ir2_version}"),
        ("文档类别", "工作稿（取当前有效版本）" if combo is None
         else "正式批准版（冻结批准组合，含批准版本组合章）"),
        ("生成方式", "平台自动排版（内置模板；正式军标模板待授权后替换）"),
    ]
    if combo is not None:
        cover_meta.insert(3, ("批准记录", str(combo.get("record_id") or "—")))
    demo_rules = _uses_demo_standard(ir2, ir4)
    if ir4:
        remaining = sum(i.get("severity") == "unverified" for i in ir4.get("issues", []))
        status = {"pass": "通过", "fail": "未通过", "incomplete": "验证不完整"}.get(ir4.get("overall"), "未知")
        cover_meta.append(("校验结论", f"{status}，{remaining} 条未验证记录"))
    if demo_rules:
        cover_meta.append(("适用范围", _DEMO_NOTICE))
    _add_cover(doc, title, cover_meta)
    doc.add_heading("设计文档", level=1)
    towfish = _towfish_inputs(ir3)
    if towfish:
        _add_towfish_design(doc, towfish)
        geometry = (ir3 or {}).get("geometry_summary") or {}
        box = geometry.get("bbox_mm")
        if (geometry.get("source") == "extracted" and isinstance(box, (list, tuple)) and len(box) == 3
                and all(type(x) in (int, float) and 0 < x < float("inf") for x in box)):
            dims = " × ".join(f"{x:.3f}".rstrip("0").rstrip(".") for x in box)
            doc.add_paragraph(f"STEP 实测外包尺寸（X × Y × Z）为 {dims} mm。")
        if ir4 and ir4.get("overall") == "incomplete":
            doc.add_paragraph("自动校验已结束，仍有未核实项。请在工程使用前复核，不可直接据此加工。")
    elif ir2:
        doc.add_paragraph("以下为方案阶段的设计草稿，请对照建模输入与校验报告复核。")
        _add_markdown_body(doc, str(ir2.get("design_document") or ""))
    else:
        doc.add_paragraph("IR2 尚未生成。")
    params = list((ir2 or {}).get("parameters") or [])
    _add_param_table(doc, params)
    _add_trace_chapter(doc, params)
    if demo_rules:
        doc.add_paragraph(_DEMO_NOTICE)
    _add_validation_chapter(doc, ir4)
    # 历史校验原文需保留，避免将「未经公式验证」误读成「由系统估算」。
    if any(i.get("constraint_id") == "CHK-EST-UNVERIFIED" and "个估算参数" in str(i.get("message"))
           for i in (ir4 or {}).get("issues") or []):
        sources = [_source_label(p) for p in params if p.get("source_type") == "estimated"]
        labels = [s for s in _SOURCE_REF_LABEL.values() if s in sources]
        if labels:
            doc.add_paragraph("原校验记录将未经公式复算的参数统称为“估算参数”。其中包含"
                              + "、".join(labels) + "。具体来源见参数表，仍需按记录复核。")
    if combo is not None:
        _add_combo_chapter(doc, combo)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
