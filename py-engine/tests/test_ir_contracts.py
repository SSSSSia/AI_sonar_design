"""IR 契约测试（宪法 §9.2）。

contracts/ir/ 是单一事实源（A-04）：本测试用合法/非法示例实例校验 Schema 本身的
约束力——A-06（缺来源的参数不允许进入 IR2）与 P2 附录字段在此固化。
Schema 变更必须同步更新本测试（同一 commit）。
"""

import json
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"


def _load(name: str) -> dict:
    with open(CONTRACTS / "ir" / name, encoding="utf-8") as f:
        return json.load(f)


def _validate(schema: dict, instance: dict) -> None:
    Draft202012Validator.check_schema(schema)  # Schema 自身必须合法
    Draft202012Validator(schema).validate(instance)


def test_all_ir_schemas_are_valid_json_schema() -> None:
    for i in range(6):
        _load(f"ir{i}.schema.json")


def test_ir0_minimal() -> None:
    _validate(_load("ir0.schema.json"), {"raw_text": "设计一型拖曳线列阵声呐"})


def test_ir0_attachments_form() -> None:
    """T18.5 加法演进：含 attachments 合法实例（旧快照无此字段仍合法，见 test_ir0_minimal）。"""
    _validate(_load("ir0.schema.json"), {
        "raw_text": "参考该图设计拖曳体",
        "attachments": [
            {"bucket": "session-attachments", "object_key": "0123456789abcdef/ref-photo.png",
             "sha256": "ab" * 32},
        ],
    })


def test_ir0_attachments_rejects_unknown_key() -> None:
    import jsonschema
    with pytest.raises(jsonschema.ValidationError):
        _validate(_load("ir0.schema.json"), {
            "raw_text": "x",
            "attachments": [{"bucket": "session-attachments", "object_key": "0123456789abcdef/a.png",
                             "extra": 1}],
        })


def test_ir0_attachments_rejects_foreign_bucket() -> None:
    """bucket 白名单（const session-attachments）——防用户注入任意桶引用。"""
    import jsonschema
    with pytest.raises(jsonschema.ValidationError):
        _validate(_load("ir0.schema.json"), {
            "raw_text": "x",
            "attachments": [{"bucket": "step-models", "object_key": "0123456789abcdef/a.step"}],
        })


def test_ir0_attachments_rejects_fourth() -> None:
    import jsonschema
    item = {"bucket": "session-attachments", "object_key": "0123456789abcdef/a.png"}
    with pytest.raises(jsonschema.ValidationError):
        _validate(_load("ir0.schema.json"), {
            "raw_text": "x", "attachments": [dict(item), dict(item), dict(item), dict(item)],
        })


def test_ir0_attachments_rejects_bad_object_key() -> None:
    """object_key 必须为 sha256 前 16 位内容寻址形态（上传端点产出，防路径注入）。"""
    import jsonschema
    with pytest.raises(jsonschema.ValidationError):
        _validate(_load("ir0.schema.json"), {
            "raw_text": "x",
            "attachments": [{"bucket": "session-attachments", "object_key": "…/a.png"}],
        })


def test_ir1_structure() -> None:
    ir1 = {
        "objectives": [
            {"dimension": "声阵规模", "value": "64 元", "explicit": True},
            {"dimension": "工作深度", "value": None, "explicit": False},
        ],
        "missing_items": ["工作深度未给出"],
        "sub_queries": ["q1", "q2", "q3", "q4"],
        "retrieved_context": [{"doc_id": "D-01", "location": "p.12 §3", "snippet": "..."}],
    }
    _validate(_load("ir1.schema.json"), ir1)
    # 子查询必须 4~8 条
    ir1["sub_queries"] = ["only-one"]
    with pytest.raises(Exception):
        _validate(_load("ir1.schema.json"), ir1)


def test_ir1_device_type_forms() -> None:
    """T19.3（ADR-019 决策 2）：device_type optional——合法/旧快照省略/类型非法。"""
    schema = _load("ir1.schema.json")
    ir1 = {
        "objectives": [{"dimension": "类型", "value": "侧扫拖鱼", "explicit": True}],
        "missing_items": [],
        "sub_queries": ["q1", "q2", "q3", "q4"],
        "retrieved_context": [],
    }
    _validate(schema, ir1)  # 旧快照形态（无 device_type）合法
    _validate(schema, dict(ir1, device_type="侧扫声呐拖鱼"))
    with pytest.raises(Exception):
        _validate(schema, dict(ir1, device_type=123))  # 非 string 拒绝


VALID_PARAMETER = {
    "id": "P-014",
    "name": "声阵段外径",
    "value": 27,
    "unit": "mm",
    "source_type": "case",
    "source_ref": "K-118",
    "derivation": "引用拖曳阵设计案例阈值",
    "confidence": "high",
    "trace_id": "T-0042",
}


def test_ir2_parameter_requires_source() -> None:
    schema = _load("ir2.schema.json")
    ir2 = {"design_document": "# 方案", "parameters": [VALID_PARAMETER]}
    _validate(schema, ir2)

    # A-06：缺 source_type/source_ref/derivation/trace_id 任一项均非法
    for missing in ("source_type", "source_ref", "derivation", "trace_id"):
        bad = {k: v for k, v in VALID_PARAMETER.items() if k != missing}
        with pytest.raises(Exception):
            _validate(schema, {"design_document": "# 方案", "parameters": [bad]})

    # source_type 只允许四分类
    bad = dict(VALID_PARAMETER, source_type="guessed")
    with pytest.raises(Exception):
        _validate(schema, {"design_document": "# 方案", "parameters": [bad]})

    # device_type（T19.3，ADR-019 决策 2）：合法/旧快照省略/类型非法
    _validate(schema, dict(ir2, device_type="侧扫声呐拖鱼"))
    with pytest.raises(Exception):
        _validate(schema, dict(ir2, device_type=["拖鱼"]))  # 非 string 拒绝


def test_ir3_feature_links_param() -> None:
    ir3 = {
        "cadquery_script": "import cadquery as cq\n...",
        "step_file": {"bucket": "step-models", "object_key": "sessions/s1/rev1.step"},
        "features": [
            {"feature_id": "F-07", "segment": "声阵段", "geometry": {"outer_dia_mm": 27}, "linked_param_id": "P-014"}
        ],
    }
    _validate(_load("ir3.schema.json"), ir3)


def test_ir3_legacy_form_still_valid_after_phase7() -> None:
    """T7.1 加法演进回归：PHASE-007 之前的旧形态（无新字段、linked 非空、geometry 自由 object）仍合法。"""
    ir3 = {
        "cadquery_script": "import cadquery as cq\n...",
        "step_file": {"bucket": "step-models", "object_key": "sessions/s1/rev1.step"},
        "features": [
            {"feature_id": "F-001", "segment": "model",
             "geometry": {"linked_param": "P-004", "note": "占位镜像（旧数据）"},
             "linked_param_id": "P-004"},
        ],
    }
    _validate(_load("ir3.schema.json"), ir3)


def test_ir3_phase7_extracted_form_valid() -> None:
    """T7.1 新形态：实测分段 + 几何数值 + linked_param_id=null 如实未联动 + 顶层 geometry_summary。"""
    ir3 = {
        "cadquery_script": "import cadquery as cq\n...",
        "step_file": {"bucket": "step-models", "object_key": "s1/sonar_model.step"},
        "features": [
            {"feature_id": "F-001", "segment": "SEG-01",
             "geometry": {"bbox_mm": [54.0, 54.0, 480.0], "volume_mm3": 1099320.5,
                          "center_mm": [0.0, 0.0, 240.0], "linked_dim": 2},
             "linked_param_id": "P-004"},
            {"feature_id": "F-002", "segment": "SEG-02",
             "geometry": {"bbox_mm": [40.0, 40.0, 1200.0], "volume_mm3": 1507964.4,
                          "center_mm": [0.0, 0.0, 3720.0]},
             "linked_param_id": None},
        ],
        "geometry_summary": {
            "source": "extracted",
            "bbox_mm": [54.0, 54.0, 4800.0],
            "volume_mm3": 4215000.0,
            "part_count": 2,
        },
    }
    _validate(_load("ir3.schema.json"), ir3)


def test_ir3_phase7_extraction_failed_summary_valid() -> None:
    """T7.1 降级形态：提取失败如实无数值（不造假 0，A-16）。"""
    ir3 = {
        "cadquery_script": "import cadquery as cq\n...",
        "step_file": {"bucket": "step-models", "object_key": "s1/sonar_model.step"},
        "features": [],
        "geometry_summary": {"source": "extraction_failed", "detail": "subprocess timeout after 60s"},
    }
    _validate(_load("ir3.schema.json"), ir3)
    # 旧快照（无 geometry_summary）依然合法
    del ir3["geometry_summary"]
    _validate(_load("ir3.schema.json"), ir3)


def test_ir3_phase7_new_fields_constraints() -> None:
    schema = _load("ir3.schema.json")
    base = {
        "cadquery_script": "import cadquery as cq\n...",
        "step_file": {"bucket": "step-models", "object_key": "s1/sonar_model.step"},
        "features": [],
    }
    # source 枚举外的值非法
    bad = dict(base, geometry_summary={"source": "guessed"})
    with pytest.raises(Exception):
        _validate(schema, bad)
    # geometry_summary 未知名拒绝（additionalProperties: false）
    bad = dict(base, geometry_summary={"source": "extracted", "unknown": 1})
    with pytest.raises(Exception):
        _validate(schema, bad)
    # bbox_mm 长度必须为 3
    bad = dict(base, geometry_summary={"source": "extracted", "bbox_mm": [1.0, 2.0]})
    with pytest.raises(Exception):
        _validate(schema, bad)
    # linked_param_id 缺失仍非法（required 保留，只是放宽为可 null）
    bad = dict(base, features=[{"feature_id": "F-001", "segment": "SEG-01", "geometry": {}}])
    with pytest.raises(Exception):
        _validate(schema, bad)


def test_ir3_t160_reference_used_forms() -> None:
    """T16.0 A0-4：reference_used 两形态合法、旧快照（无此字段）仍合法、未知名拒绝。"""
    schema = _load("ir3.schema.json")
    base = {
        "cadquery_script": "import cadquery as cq\n...",
        "step_file": {"bucket": "step-models", "object_key": "s1/sonar_model.step"},
        "features": [],
    }
    # used=true：完整来源（catalog_version/score/prompt/rules 为可选）
    _validate(schema, dict(base, reference_used={
        "used": True, "ref_id": "towed_array_system_twin",
        "file": "towed_array_system_twin.py", "sha256": "a" * 64,
        "catalog_version": "2.0", "match_grade": "type_matched", "score": 0.6215,
        "generation_source": "cache_hit", "prompt_version": "2", "rules_version": "2",
    }))
    # used=true：仅必填集合法（可选字段按实际有无给——无分数不造值，A-16）
    _validate(schema, dict(base, reference_used={
        "used": True, "ref_id": "x", "file": "x.py", "sha256": "b" * 64,
        "match_grade": "weak_keyword", "generation_source": "fresh_llm",
    }))
    # used=true：配方确定性执行来源（T19.2，ADR-019 决策 1 枚举加值；无 prompt 字段合法）
    _validate(schema, dict(base, reference_used={
        "used": True, "ref_id": "towfish-recipe", "file": "towfish_recipe.py",
        "sha256": "c" * 64, "match_grade": "type_matched",
        "generation_source": "deterministic_recipe",
    }))
    # used=true：exact_type 匹配等级（T19.4，ADR-019 决策 3 枚举加值——无 score 合法）
    _validate(schema, dict(base, reference_used={
        "used": True, "ref_id": "towfish-recipe", "file": "towfish_recipe.py",
        "sha256": "d" * 64, "match_grade": "exact_type",
        "generation_source": "deterministic_recipe",
    }))
    # used=true 缺必填（sha256）非法（if/then 约束）
    with pytest.raises(Exception):
        _validate(schema, dict(base, reference_used={
            "used": True, "ref_id": "x", "file": "x.py",
            "match_grade": "type_matched", "generation_source": "fresh_llm",
        }))
    # used=false：如实记录 reason（A-14），无分数不造值
    _validate(schema, dict(base, reference_used={"used": False, "reason": "no_match"}))
    # reason 枚举外非法
    with pytest.raises(Exception):
        _validate(schema, dict(base, reference_used={"used": False, "reason": "whatever"}))
    # 未知名拒绝（additionalProperties: false）
    with pytest.raises(Exception):
        _validate(schema, dict(base, reference_used={"used": False, "unknown": 1}))
    # 旧快照（无 reference_used）依然合法（加法演进）
    _validate(schema, base)


def test_ir4_issue_suggestion_only_local_back() -> None:
    schema = _load("ir4.schema.json")
    ir4 = {
        "overall": "fail",
        "issues": [
            {"constraint_id": "C-001", "severity": "error",
             "related_params": ["P-014"], "related_features": ["F-07"],
             "suggestion": "back_to_A2"}
        ],
    }
    _validate(schema, ir4)
    # 回退建议只允许局部回环目标（A-11）
    bad = json.loads(json.dumps(ir4))
    bad["issues"][0]["suggestion"] = "rerun_all"
    with pytest.raises(Exception):
        _validate(schema, bad)


def test_ir4_three_level_severity_and_optional_suggestion() -> None:
    """T2.1 契约微扩：severity 增加 info（三级风险）；info 级可不带 suggestion。"""
    schema = _load("ir4.schema.json")
    ir4 = {
        "overall": "pass",
        "issues": [
            {"constraint_id": "CHK-EST-001", "severity": "info",
             "related_params": ["P-003"],
             "related_features": [],
             "message": "2 个估算参数未经公式验证，请人工复核"},
            {"constraint_id": "CHK-CASE-001", "severity": "warning",
             "related_params": ["P-005", "P-009"], "related_features": [],
             "message": "阵元总数案例候选冲突：16 vs 32", "suggestion": "back_to_A2"},
        ],
    }
    _validate(schema, ir4)
    # severity 只允许三级，无第四级
    bad = {"overall": "pass", "issues": [{"constraint_id": "X", "severity": "critical",
                                          "related_params": [], "related_features": []}]}
    with pytest.raises(Exception):
        _validate(schema, bad)


def test_ir4_csr_field_additive_evolution() -> None:
    """T9.2 契约加法演进：可空 csr（0–100 两位小数）；旧快照（无 csr）双形态兼容。"""
    schema = _load("ir4.schema.json")
    # 旧形态（历史快照）：无 csr 字段仍合法
    old_form = {"overall": "pass", "issues": []}
    _validate(schema, old_form)
    # 新形态：数值
    _validate(schema, {"overall": "pass", "issues": [], "csr": 87.5})
    # 新形态：null（无有效检查，A-16 不造假）
    _validate(schema, {"overall": "pass", "issues": [], "csr": None})
    # 越界 / 类型错误非法
    with pytest.raises(Exception):
        _validate(schema, {"overall": "pass", "issues": [], "csr": 150})
    with pytest.raises(Exception):
        _validate(schema, {"overall": "pass", "issues": [], "csr": "95"})


def test_ir5_writeback_pending_by_default() -> None:
    schema = _load("ir5.schema.json")
    ir5 = {
        "candidates": [{"type": "case", "payload": {"name": "拖曳阵案例"}, "dedup_status": "new"}],
        "writeback_status": "pending",
    }
    _validate(schema, ir5)
    # 非法状态值
    with pytest.raises(Exception):
        _validate(schema, {"candidates": [], "writeback_status": "auto_written"})


def test_ws_message_schema() -> None:
    with open(CONTRACTS / "ws" / "ws-message.schema.json", encoding="utf-8") as f:
        schema = json.load(f)
    msg = {
        "type": "task_progress",
        "session_id": "s-001",
        "task_id": "t-001",
        "timestamp": "2026-09-17T08:00:00Z",
        "payload": {"stage": "A3", "status": "running", "progress": 40},
    }
    _validate(schema, msg)
    # 裸字符串载荷不允许（宪法 §5.5）
    with pytest.raises(Exception):
        _validate(schema, {"type": "task_progress", "session_id": "s", "timestamp": "2026-09-17T08:00:00Z",
                           "payload": "running A3"})


def test_ir3_t151_display_transforms_forms() -> None:
    """T15.1（ADR-014 §3）：display_transforms 两形态合法、旧快照（无此字段）仍合法、未知名拒绝。"""
    schema = _load("ir3.schema.json")
    base = {
        "cadquery_script": "import cadquery as cq\n...",
        "step_file": {"bucket": "step-models", "object_key": "s1/sonar_model.step"},
        "features": [],
    }
    # 完整形态（param_id 关联 IR2 参数；rule/reason 可选按实际有无给）
    _validate(schema, dict(base, display_transforms=[
        {"param_id": "P-AMP", "physical_mm": 1500.0, "visual_mm": 450.0,
         "rule": "min(doc_amplitude,radius*40)", "reason": "视觉自适应"},
    ]))
    # param_id=null（纯视觉说明）合法；负值振幅合法
    _validate(schema, dict(base, display_transforms=[
        {"param_id": None, "physical_mm": -1500.0, "visual_mm": -400.0},
    ]))
    # 缺 visual_mm 非法（required）
    with pytest.raises(Exception):
        _validate(schema, dict(base, display_transforms=[{"param_id": "P", "physical_mm": 1.0}]))
    # 未知名拒绝（additionalProperties: false）
    with pytest.raises(Exception):
        _validate(schema, dict(base, display_transforms=[
            {"param_id": None, "physical_mm": 1.0, "visual_mm": 1.0, "unknown": 1}]))
    # 旧快照（无 display_transforms）依然合法（加法演进）
    _validate(schema, base)


def test_ir3_t152_param_mapping_forms() -> None:
    """T15.2（ADR-014 §2）：param_mapping 三态合法、verified 缺 basis 非法（if/then）、
    未知名拒绝、旧快照（无此字段）仍合法。"""
    schema = _load("ir3.schema.json")
    base = {
        "cadquery_script": "import cadquery as cq\n...",
        "step_file": {"bucket": "step-models", "object_key": "s1/sonar_model.step"},
        "features": [],
    }
    full = {
        "version": "1", "identity_basis": "declared_objects",
        "objects": [
            {"object_id": "elem-01", "role": "array_element", "feature_id": "F-003",
             "status": "verified", "basis": "symmetric_class", "symmetric_size": 16,
             "params": [{"param_id": "P-D", "dim_type": "diameter",
                         "measured_mm": 12.0, "measurement": "radius_derived"}]},
            {"object_id": "x", "role": "bracket", "feature_id": None,
             "status": "ambiguous",
             "params": [{"param_id": "P-L", "dim_type": "length",
                         "measured_mm": None, "measurement": "none"}]},
            {"object_id": "y", "role": "rod", "feature_id": None, "status": "unmatched",
             "params": []},
        ],
    }
    _validate(schema, dict(base, param_mapping=full))
    # verified 缺 basis 非法（if/then）
    bad = {"version": "1", "identity_basis": "declared_objects",
           "objects": [{"object_id": "a", "role": "r", "feature_id": "F-001",
                        "status": "verified",
                        "params": [{"param_id": "P", "dim_type": "length",
                                    "measured_mm": 1.0, "measurement": "bbox_axis"}]}]}
    with pytest.raises(Exception):
        _validate(schema, dict(base, param_mapping=bad))
    # status 枚举外 / measurement 枚举外 / 未知名拒绝
    with pytest.raises(Exception):
        _validate(schema, dict(base, param_mapping={
            "version": "1", "identity_basis": "declared_objects",
            "objects": [{"object_id": "a", "role": "r", "feature_id": None,
                         "status": "maybe", "params": []}]}))
    with pytest.raises(Exception):
        _validate(schema, dict(base, param_mapping={
            "version": "1", "identity_basis": "declared_objects",
            "objects": [{"object_id": "a", "role": "r", "feature_id": None,
                         "status": "unmatched",
                         "params": [{"param_id": "P", "dim_type": "length",
                                     "measured_mm": None, "measurement": "guessed"}]}]}))
    # 旧快照（无 param_mapping）依然合法（加法演进）
    _validate(schema, base)
