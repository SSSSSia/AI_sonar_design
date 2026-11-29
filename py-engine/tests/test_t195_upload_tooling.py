# -*- coding: utf-8 -*-
"""T19.5 上传入库工装测试（PHASE-019，ADR-019 决策 4）。

- upload_reference 端点：kind 校验/透传 insert/登记即派发验证（任务 delay 捕获）
- ref_validate 任务：script 三件套报告/recipe 抽样报告/异常落 failed（A-16）
- ref_store.set_validation 真库回写（insert→set→读取→SQL 清理；PG 不可达 skip）

storage/worker 全 monkeypatch（照 t161/t164 形态）；真库用例需 .env+PG。
"""
from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.ref_scripts import upload_reference
from cad_engine import recipe
from storage import object_store, ref_store
from worker.tasks import ref_validate_task

_REPO = Path(__file__).resolve().parents[2]
RECIPE_SRC = (_REPO / "scripts" / "recipes" / "towfish_recipe.py").read_text(encoding="utf-8")


def _upload_file(name: str = "demo.py", text: str = "RESULT = 1\n"):
    return SimpleNamespace(filename=name, file=io.BytesIO(text.encode("utf-8")))


class _Capture:
    def __init__(self):
        self.insert_kwargs: dict | None = None
        self.validations: list[dict] = []
        self.delayed: list[list] = []


@pytest.fixture()
def _cap(monkeypatch):
    cap = _Capture()
    row = {"id": "row-1", "ref_id": "demo", "version": 1, "kind": None, "validation": None}

    def fake_insert(**kwargs):
        cap.insert_kwargs = kwargs
        return {**row, "kind": kwargs.get("kind")}

    def fake_set(row_id, report):
        cap.validations.append({"row_id": row_id, **report})
        return {**row, "validation": report}

    monkeypatch.setattr(ref_store, "find_by_content", lambda rid, sha: None)
    monkeypatch.setattr(ref_store, "next_version", lambda rid: 1)
    monkeypatch.setattr(ref_store, "insert_row", fake_insert)
    monkeypatch.setattr(ref_store, "set_validation", fake_set)
    monkeypatch.setattr(object_store, "upload_bytes", lambda *a, **k: None)

    class _FakeTask:
        def delay(self, *a):
            cap.delayed.append(list(a))
            return SimpleNamespace(id="task-1")

    monkeypatch.setattr("worker.tasks.ref_validate_task", _FakeTask())
    return cap


class TestUploadEndpoint:
    def test_kind_invalid_400(self, _cap):
        with pytest.raises(Exception) as ei:
            upload_reference(file=_upload_file(), ref_id="demo", kind="widget",
                             sonar_types=[], keywords=[], user="admin")
        assert "kind" in str(ei.value)

    def test_recipe_upload_dispatches_validation(self, _cap):
        out = upload_reference(file=_upload_file(text=RECIPE_SRC), ref_id="demo",
                               sonar_types=[], keywords=[], kind="recipe", user="admin")
        assert _cap.insert_kwargs["kind"] == "recipe"
        assert _cap.validations[0]["status"] == "running"  # 登记即置 running
        assert _cap.delayed and _cap.delayed[0] == ["row-1"]  # 任务按 row_id 派发
        assert out["validation_dispatched"] is True
        assert out["row"]["validation"]["status"] == "running"

    def test_script_upload_default_kind(self, _cap):
        # 注：Form("script") 缺省仅在 FastAPI DI 下解析——直调须显式传（缺省语义由 DI 保证）
        out = upload_reference(file=_upload_file(), ref_id="demo",
                               sonar_types=[], keywords=[], kind="script", user="admin")
        assert _cap.insert_kwargs["kind"] == "script"
        assert out["validation_dispatched"] is True


class TestRefValidateTask:
    def test_script_validation_report(self, monkeypatch):
        reports: list[dict] = []
        monkeypatch.setattr(ref_store, "get_row",
                            lambda rid: {"id": rid, "kind": "script",
                                         "bucket": "ref-scripts", "object_key": "x/y.py",
                                         "ref_id": "demo"})
        monkeypatch.setattr(ref_store, "set_validation",
                            lambda rid, rep: reports.append(rep) or {"id": rid})
        monkeypatch.setattr(object_store, "download_text", lambda b, k: "RESULT = 1\n")
        from cad_engine import quality, sandbox

        monkeypatch.setattr(sandbox, "run_in_subprocess",
                            lambda code, time_limit_s=120: {
                                "ok": True, "error": "", "auto_exported": True,
                                "step_files": ["/tmp/f.step"], "workdir": Path("/tmp")})
        monkeypatch.setattr(quality, "check_connectivity",
                            lambda p: {"solids": 1, "valid": True, "components": 1,
                                       "connected": True, "min_pair_overlap_ratio": None})
        monkeypatch.setattr(quality, "measure_step",
                            lambda p: {"measured": True, "overall_bbox_mm": [10, 10, 10],
                                       "overall_volume_mm3": 1.0, "part_count": 1})
        out = ref_validate_task("row-1")
        assert reports[-1]["status"] == "passed"
        assert reports[-1]["kind"] == "script"
        assert reports[-1]["connectivity"]["connected"] is True
        assert out["status"] == "passed"

    def test_recipe_validation_report(self, monkeypatch):
        reports: list[dict] = []
        monkeypatch.setattr(ref_store, "get_row",
                            lambda rid: {"id": rid, "kind": "recipe",
                                         "bucket": "ref-scripts", "object_key": "x/r.py",
                                         "ref_id": "demo-recipe"})
        monkeypatch.setattr(ref_store, "set_validation",
                            lambda rid, rep: reports.append(rep) or {"id": rid})
        monkeypatch.setattr(object_store, "download_text", lambda b, k: RECIPE_SRC)
        monkeypatch.setattr(recipe, "sample_validate_source",
                            lambda source, origin="<recipe>", time_limit_s=180, samples=None: {
                                "recipe": origin, "all_pass": True, "samples": []})
        out = ref_validate_task("row-2")
        assert reports[-1]["status"] == "passed"
        assert reports[-1]["all_pass"] is True
        assert out["status"] == "passed"

    def test_validator_exception_lands_failed_report(self, monkeypatch):
        reports: list[dict] = []
        monkeypatch.setattr(ref_store, "get_row",
                            lambda rid: {"id": rid, "kind": "recipe",
                                         "bucket": "ref-scripts", "object_key": "x/r.py",
                                         "ref_id": "demo-recipe"})
        monkeypatch.setattr(ref_store, "set_validation",
                            lambda rid, rep: reports.append(rep) or {"id": rid})
        monkeypatch.setattr(object_store, "download_text",
                            lambda b, k: (_ for _ in ()).throw(RuntimeError("minio down")))
        out = ref_validate_task("row-3")
        assert reports[-1]["status"] == "failed"  # 异常如实落 failed（A-16），不抛不挂 running
        assert "minio down" in reports[-1]["error"]
        assert out["status"] == "failed"


class TestSetValidationRealDb:
    def test_roundtrip(self):
        try:
            conn = ref_store._connect()
        except Exception as exc:  # noqa: BLE001 - PG 不可达跳过（全量套件有 env）
            pytest.skip(f"PG 不可达: {exc}")
        conn.close()
        row = ref_store.insert_row(
            ref_id="zztest-t195", version=1, file_name="zz.py", title=None, description=None,
            domain=None, domain_rules=None, sonar_types=[], keywords=[],
            bucket="ref-scripts", object_key="zztest-t195/v1/zz.py",
            content_sha256="0" * 64, status="pending", source_type="manual_upload",
            source_note=None, created_by="t195", kind="recipe",
            validation={"status": "running"})
        out = ref_store.set_validation(row["id"], {"status": "passed", "kind": "recipe"})
        assert out["validation"]["status"] == "passed"
        assert ref_store.get_row(row["id"])["kind"] == "recipe"
        with ref_store._connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM ref_scripts WHERE ref_id = 'zztest-t195'")
