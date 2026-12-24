"""Live recipe and model gaps, reproduced without a model or database."""
import io

from docx import Document

from agents.a2_scheme.evidence import candidate, resolve
from docgen.export_docx import export_session_docx


def test_missing_and_unverified_values_remain_distinct_in_report():
    values = [candidate(dict(name=k, value=v, source="retrieved"), [])
              for k, v in [("材料", "未明确"), ("连接方式", "卸扣")]]
    params, reviews = resolve({}, values)
    assert len(reviews) == 2 and all(p["value"] is None for p in params)
    assert "缺少设计条件" in params[0]["derivation"]
    assert "文献候选值" in params[1]["derivation"]
    check = dict(overall="incomplete", coverage=dict(checked=11, applicable=13, ratio=84.62),
                 issues=[dict(constraint_id="CHK-RECIPE-COVERAGE", severity="info", message="11/13")])
    report = export_session_docx({}, dict(parameters=params), None, check, 1)
    doc = Document(io.BytesIO(report))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "84.62%" in text and "必需尺寸均计入分母" in text
    assert "待补充或核实" in text and "约束内提议" not in text
