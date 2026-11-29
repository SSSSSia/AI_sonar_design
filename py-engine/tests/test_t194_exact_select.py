# -*- coding: utf-8 -*-
"""T19.4 元数据确定性选例测试（PHASE-019，ADR-019 决策 3）。

- exact_type 命中：recipe/script 两 kind、无 score 键（A-16 不造值）
- 确定性排序：recipe 优先于 script（配方执行优先于注入）
- exact 未命中 → 词法路径逐字节回滚（type_matched 照旧）；device_type=None 同
- exact 命中条目读取失败 → 跳过下一候选/词法兜底
- agent 透传：IR2 device_type → select_reference(device_type=…)（recorder 捕获）
- 契约形态（match_grade exact_type）详见 test_ir_contracts.py（同 commit）
db 源 storage 全 monkeypatch 照 t161 形态；file 源 tmp 目录照 governance 桩法。
"""
from __future__ import annotations

import hashlib
import sys
import uuid as uuid_mod
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app_config
from agents.a3_cad.agent import A3Agent
from cad_engine.reference import CodeSearchService
from storage import object_store, ref_store

SCRIPT_BODY = "RESULT = 'towed-script'\n"
RECIPE_BODY = "PARAM_SCHEMA = {'required': [{'id': 'a', 'name_match': 'A'}]}\n"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _row(rid: str, content: str, sonar_types: list[str], kind: str = "script",
         domain: str = "towed_array", keywords: list[str] | None = None,
         file_name: str | None = None) -> dict:
    fn = file_name or f"{rid}.py"
    return {
        "id": str(uuid_mod.uuid4()), "ref_id": rid, "version": 1, "file_name": fn,
        "title": None, "description": "t194 单测", "domain": domain, "domain_rules": None,
        "kind": kind, "sonar_types": sonar_types, "keywords": keywords or [],
        "bucket": "ref-scripts", "object_key": f"{rid}/v1/{fn}",
        "content_sha256": _sha(content), "status": "active",
        "source_type": "manual_upload", "source_note": None,
        "created_by": "t194", "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00", "_content": content,
    }


@pytest.fixture()
def db(monkeypatch):
    rows: list[dict] = []

    def fake_download(bucket: str, object_key: str) -> str:
        for r in rows:
            if r["bucket"] == bucket and r["object_key"] == object_key:
                return r["_content"]
        raise RuntimeError(f"object not found: {object_key}")

    monkeypatch.setattr(app_config, "REF_SOURCE", "db")
    monkeypatch.setattr(ref_store, "snapshot_fingerprint",
                        lambda: [(r["ref_id"], r["version"], r["status"], r["updated_at"]) for r in rows])
    monkeypatch.setattr(ref_store, "get_active_rows", lambda: list(rows))
    monkeypatch.setattr(object_store, "download_text", fake_download)
    return rows


TOWED_DOC = "# 拖曳线列阵声呐 CAD 设计文档\n水听器布置"
TOWFISH_DOC = "# 侧扫声呐拖鱼 CAD 设计文档\n圆柱耐压段两端截锥"


class TestExactTypeMatch:
    def test_exact_recipe_hit(self, db):
        db.append(_row("towfish-recipe", RECIPE_BODY, ["侧扫声呐", "拖鱼"], kind="recipe"))
        svc = CodeSearchService()
        content, match = svc.select_reference(TOWFISH_DOC, device_type="拖鱼")
        assert match["grade"] == "exact_type" and match["kind"] == "recipe"
        assert match["ref_id"] == "towfish-recipe"
        assert "score" not in match  # 无相似度打分，A-16 不造值
        assert content == RECIPE_BODY and svc.last_reason is None

    def test_exact_script_hit(self, db):
        db.append(_row("towed_twin", SCRIPT_BODY, ["拖曳线列阵声呐"], keywords=["水听器"]))
        svc = CodeSearchService()
        _, match = svc.select_reference(TOWED_DOC, device_type="拖曳线列阵声呐")
        assert match["grade"] == "exact_type" and match["kind"] == "script"

    def test_recipe_precedes_script(self, db):
        """同类型双命中：recipe 优先（确定性执行优先于注入，ADR-019 决策 1）。"""
        db.append(_row("aaa-script", SCRIPT_BODY, ["拖鱼"], kind="script"))
        db.append(_row("zzz-recipe", RECIPE_BODY, ["拖鱼"], kind="recipe"))
        svc = CodeSearchService()
        _, match = svc.select_reference(TOWFISH_DOC, device_type="拖鱼")
        assert match["kind"] == "recipe" and match["ref_id"] == "zzz-recipe"

    def test_exact_miss_falls_back_lexical(self, db):
        """device_type 无命中 → 词法路径照旧（keywords 命中 type_matched）。"""
        db.append(_row("towed_twin", SCRIPT_BODY, ["拖曳线列阵声呐"], keywords=["水听器"]))
        svc = CodeSearchService()
        _, match = svc.select_reference(TOWED_DOC, device_type="声呐浮标")
        assert match["grade"] == "type_matched"  # 回滚：词法路径逐字节

    def test_device_type_none_lexical(self, db):
        db.append(_row("towed_twin", SCRIPT_BODY, ["拖曳线列阵声呐"], keywords=["水听器"]))
        svc = CodeSearchService()
        _, match = svc.select_reference(TOWED_DOC, device_type=None)
        assert match["grade"] == "type_matched"
        _, match2 = svc.select_reference(TOWED_DOC)  # 不传参=旧行为
        assert match2["grade"] == "type_matched" and match2 == match

    def test_exact_read_fail_skips_to_next(self, db):
        """exact 命中条目读取失败 → 跳过下一候选（第二个 exact 命中顶上）。"""
        bad = _row("bad-recipe", RECIPE_BODY, ["拖鱼"], kind="recipe")
        del bad["_content"]  # 桩 download 按键命中后取 _content——缺键即读取失败（KeyError→读取失败语义）
        good = _row("good-recipe", RECIPE_BODY.replace("A", "A2"), ["拖鱼"], kind="recipe",
                    file_name="good_recipe.py")
        db.extend([bad, good])
        svc = CodeSearchService()
        _, match = svc.select_reference(TOWFISH_DOC, device_type="拖鱼")
        assert match["ref_id"] == "good-recipe"  # 跳过读取失败候选

    def test_domain_equality_match(self, db):
        db.append(_row("towed_twin", SCRIPT_BODY, ["拖曳线列阵声呐"], domain="side_scan_towfish"))
        svc = CodeSearchService()
        _, match = svc.select_reference(TOWED_DOC, device_type="side_scan_towfish")
        assert match["grade"] == "exact_type"  # domain 等值亦判命中

    def test_substring_containment_free_text(self, db):
        """T19.7：自由文本类型双向子串包含（对齐 A0-2 type_matched 语义）。"""
        db.append(_row("towfish-recipe", RECIPE_BODY, ["侧扫声呐", "side scan sonar", "拖鱼"],
                       kind="recipe"))
        svc = CodeSearchService()
        # A1 自由文本长名 ⊇ 词表短名
        _, m1 = svc.select_reference(TOWFISH_DOC, device_type="侧扫声呐拖鱼")
        assert m1["grade"] == "exact_type" and m1["ref_id"] == "towfish-recipe"
        # 词表短名 ⊆ 长名（反向包含）
        _, m2 = svc.select_reference(TOWFISH_DOC, device_type="声呐拖鱼")
        assert m2["grade"] == "exact_type"


class TestAgentPassthrough:
    def test_ir2_device_type_reaches_selector(self):
        """IR2 device_type → select_reference(device_type=…)（A3 调用点透传）。"""
        seen: dict[str, Any] = {}

        def fake_select(doc, device_type=None):
            seen["device_type"] = device_type
            return "", None

        agent = A3Agent(llm=SimpleNamespace(chat=lambda m, **k: "x"))
        agent._ref_service = SimpleNamespace(select_reference=fake_select, last_reason="no_match")
        pytest.raises(RuntimeError)  # noqa: PT011 - run 会因空 ref 走生成（llm fake 返回 x）……
        try:
            agent.run("s", {"parameters": [], "design_document": "d",
                            "device_type": "侧扫声呐拖鱼"})
        except Exception:  # noqa: BLE001 - 后续链路 mock 缺失，选例参数已捕获即可
            pass
        assert seen["device_type"] == "侧扫声呐拖鱼"

    def test_ir2_without_type_passes_none(self):
        seen: dict[str, Any] = {}

        def fake_select(doc, device_type=None):
            seen["device_type"] = device_type
            return "", None

        agent = A3Agent(llm=SimpleNamespace(chat=lambda m, **k: "x"))
        agent._ref_service = SimpleNamespace(select_reference=fake_select, last_reason="no_match")
        try:
            agent.run("s", {"parameters": [], "design_document": "d"})
        except Exception:  # noqa: BLE001 - 同上
            pass
        assert seen["device_type"] is None  # 未识别 → None（词法路径）


class TestFileSourceExact:
    def test_file_source_exact_hit(self, tmp_path, monkeypatch):
        d = tmp_path / "ref_code"
        d.mkdir()
        (d / "towfish_recipe.py").write_text(RECIPE_BODY, encoding="utf-8")
        (d / "catalog.yaml").write_text(yaml.safe_dump({
            "version": "1.0",
            "reference_files": [{"id": "towfish-recipe", "file": "towfish_recipe.py",
                                 "kind": "recipe", "sonar_types": ["侧扫声呐", "拖鱼"]}],
        }, allow_unicode=True), encoding="utf-8")
        monkeypatch.setattr(app_config, "REF_SOURCE", "file")
        svc = CodeSearchService(d)
        content, match = svc.select_reference(TOWFISH_DOC, device_type="拖鱼")
        assert match["grade"] == "exact_type" and match["kind"] == "recipe"
        assert match["catalog_version"] == "1.0"
        assert content == RECIPE_BODY
