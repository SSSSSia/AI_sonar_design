# -*- coding: utf-8 -*-
"""T11.5 单测：军标格式 Word 导出（docgen/export_docx.py）。导出字节流可被 python-docx
重开，章节标题与表格行数与快照数据一致（A-16：内置模板口径如实断言）。"""

import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docgen.export_docx import export_session_docx

IR2 = {
    "design_document": "# 总体方案\n\n## 设计说明\n\n拖曳阵分段设计，正文一段。\n\n| 参数 | 取值 |\n|---|---|\n| 缆长 | 100 |\n",
    "parameters": [
        {"id": "P-001", "name": "缆长", "value": 100, "unit": "m", "source_type": "formula",
         "source_ref": "REG-LEN#L=N*d", "derivation": "len=100 mm", "confidence": "high",
         "trace_id": "t-1"},
        {"id": "P-002", "name": "外径", "value": 27, "unit": "mm", "source_type": "standard",
         "source_ref": "GJB 23B", "derivation": "", "confidence": "medium", "trace_id": "t-2"},
        {"id": "P-003", "name": "间距", "value": 1.5, "unit": "m", "source_type": "estimated",
         "source_ref": "", "derivation": "", "confidence": "medium", "trace_id": "t-3"},
    ],
}
IR4 = {
    "overall": "pass",
    "csr": 87.5,
    "issues": [
        {"constraint_id": "CHK-GEO-NUM", "severity": "warning", "message": "间距偏差 1.5%", "suggestion": None},
        {"constraint_id": "CHK-STD", "severity": "error", "message": "外径超限", "suggestion": "back_to_A2"},
    ],
}


def _export() -> bytes:
    return export_session_docx(
        {"id": "s-1", "title": "拖曳阵基段设计", "pipeline_status": "paused"},
        IR2, ir3=None, ir4=IR4, ir2_version=3,
    )


def _reopen(data: bytes):
    import docx

    return docx.Document(io.BytesIO(data))


def test_export_reopenable_and_headings():
    doc = _reopen(_export())
    texts = [p.text for p in doc.paragraphs]
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith(("Heading", "Title"))]
    assert "拖曳阵基段设计" in headings  # 封面 Title
    for chapter in ("设计文档", "参数表", "溯源依据", "校验结论"):
        assert chapter in headings, f"缺少章: {chapter}"
    # Markdown 正文渲染：#/## 变标题
    assert "总体方案" in headings and "设计说明" in headings
    assert "拖曳阵分段设计，正文一段。" in texts


def test_export_param_table_rows():
    doc = _reopen(_export())
    # 封面 meta 表 + MD 表 + 参数表(1+3行) + issue 表 —— 找 7 列那张
    tables = [t for t in doc.tables if len(t.columns) == 7]
    assert len(tables) == 1, f"参数表应恰 1 张 7 列，实际 {len(tables)}"
    t = tables[0]
    assert len(t.rows) == 4  # 表头 + 3 参数
    assert [c.text for c in t.rows[0].cells] == ["参数ID", "名称", "数值", "单位", "来源分类", "来源依据", "使用状态"]
    assert [r.cells[6].text for r in t.rows[1:]] == ["公式推导","标准约束","估值待确认"]
    assert any("high" in p.text for p in doc.paragraphs)
    assert t.cell(1, 0).text == "P-001" and t.cell(1, 4).text == "公式计算"


def test_export_param_table_preserves_zero_but_leaves_missing_values_blank():
    data = export_session_docx(
        {"id": "s-zero", "title": "检验零值"},
        {"parameters": [{"value": 0, "confidence": 0.0}, {"value": None}]},
        ir3=None, ir4=None, ir2_version=1,
    )
    table = next(t for t in _reopen(data).tables if len(t.columns) == 7)
    assert (table.cell(1, 2).text, table.cell(1, 6).text) == ("0", "需求指定")
    assert (table.cell(2, 2).text, table.cell(2, 6).text) == ("", "未核实")


def test_export_distinguishes_user_inputs_from_estimates_without_rewriting_validation():
    refs = ["IR1.objectives", "IR1.inferred", "E1/manual", "E1/geometry", "proposed"]
    labels = ["需求输入", "需求推断", "人工修订", "几何实测", "约束内提议"]
    params = [dict(IR2["parameters"][-1], source_ref=ref) for ref in refs]
    text = "5 个估算参数未经公式验证，请人工复核"
    issues = [{"constraint_id": "CHK-EST-UNVERIFIED", "severity": "info", "message": text}]
    doc = _reopen(export_session_docx(
        {"id": "s-refs", "title": "核对来源"}, {"parameters": params},
        ir3=None, ir4={"issues": issues}, ir2_version=1,
    ))
    table = next(t for t in doc.tables if len(t.columns) == 7)
    assert [row.cells[4].text for row in table.rows[1:]] == labels
    assert [row.cells[5].text for row in table.rows[1:]] == refs
    paragraphs = [p.text for p in doc.paragraphs]
    assert all(f"{label}（1 项）" in paragraphs for label in labels)
    assert any("原校验记录" in p and "需求输入" in p for p in paragraphs)
    assert doc.tables[-1].cell(1, 2).text == text
    assert all(p["source_type"] == "estimated" for p in params)


def test_report_page_width_headers_and_demo_scope():
    from docx.shared import Mm

    ir4 = dict(IR4, issues=[{"constraint_id": "CHK-STD-UNCOVERED", "severity": "unverified",
                             "message": "外径 DEMO-STD-003 待复核"}])
    doc = _reopen(export_session_docx(
        {"id": "s-demo", "title": "设计"}, IR2, ir3=None, ir4=ir4, ir2_version=1,
    ))
    assert abs(doc.sections[-1].page_width - Mm(210)) < Mm(0.1)
    cover, _, params, issues = doc.tables
    assert "演示标准仅用于流程验证" in cover.rows[-1].cells[-1].text
    assert any("演示标准仅用于流程验证" in p.text for p in doc.paragraphs)
    assert "演示标准仅用于流程验证" not in _reopen(_export()).tables[0]._tbl.xml
    for table in doc.tables[1:]:
        assert not table.autofit
        assert table.rows[0]._tr.xpath("./w:trPr/w:tblHeader")
        assert abs(sum(c.width for c in table.columns) - Mm(174)) < Mm(0.1)
    assert params.columns[5].width > 2 * params.columns[3].width
    assert issues.columns[2].width > 4 * issues.columns[1].width


def test_export_validation_chapter_content():
    doc = _reopen(_export())
    texts = [p.text for p in doc.paragraphs]
    assert any("通过" in t and "总体结论" in t for t in texts)
    assert any("87.5 / 100" in t for t in texts)  # CSR
    issue_tables = [t for t in doc.tables if len(t.columns) == 4 and t.rows[0].cells[0].text == "约束ID"]
    assert len(issue_tables) == 1 and len(issue_tables[0].rows) == 3
    assert issue_tables[0].cell(2, 1).text == "错误"  # severity error 中文化


def test_export_missing_materials_honest():
    """素材缺失各章如实标注，不造假（IR4 None → 「尚未生成」）。"""
    data = export_session_docx({"id": "s-2", "title": "x"}, ir2=None, ir3=None, ir4=None, ir2_version=1)
    doc = _reopen(data)
    texts = [p.text for p in doc.paragraphs]
    assert any("IR2 尚未生成" in t for t in texts)
    assert any("IR4 校验报告尚未生成" in t for t in texts)

def test_towfish_uses_sealed_model_dimensions_and_approval():
    import base64
    import json
    from docgen.export_docx import _towfish_inputs
    params = dict(body_radius=82, body_length=890, nose_cone_length=180, tail_cone_length=105,
                  nose_tip_radius=9, tail_tip_radius=14, fin_chord=300, fin_half_span=160,
                  fin_thickness=8, ring_outer_radius=22, ring_inner_radius=12, ring_width=11,
                  ring_embed_length=21)
    encoded = base64.b64encode(json.dumps(params).encode()).decode()
    ir3 = {"reference_used": {"file": "towfish_recipe.py", "generation_source": "deterministic_recipe"},
           "cadquery_script": f"_params = _json.loads(_base64.b64decode('{encoded}').decode('utf-8'))"}
    doc = _reopen(export_session_docx({"title":"拖鱼", "project_name":"测试工程"}, IR2, ir3, IR4, 1,
                                      combo={"annotations":{"annotations":["本版限流程演示"], "trace_id":"private-internal"}}))
    assert "小端外径 18" in doc.tables[1].cell(1, 2).text
    assert "小端外径 28" in doc.tables[1].cell(3, 2).text
    assert any("本版限流程演示" in p.text for p in doc.paragraphs)
    assert not any("private-internal" in p.text for p in doc.paragraphs)
    assert _towfish_inputs({**ir3, "cadquery_script": "xyz"}) is None
    assert _towfish_inputs({**ir3, "reference_used": {}}) is None
