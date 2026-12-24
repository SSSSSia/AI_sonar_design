"""Replay captured A1 evidence and A2 responses without a running stack or model.

Run from the project root. Outputs go to a new folder, existing reports are never overwritten.
"""

from pathlib import Path
import sys, argparse

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "py-engine"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--save", type=Path, help="New output directory (default: verify in memory)"
    )
    args = parser.parse_args()
    if args.save and args.save.exists():
        parser.error("Output directory must be new")

    import hashlib, io, json, tempfile, zipfile, os, collections

    os.environ.update(
        REDIS_URL="redis://127.0.0.1:1/0",
        DATABASE_URL="postgresql://offline:offline@127.0.0.1:0/offline?connect_timeout=1",
        CAD_VISION_CHECK="0",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
    )
    os.environ.pop("SILICONFLOW_API_KEY", None)
    os.environ.pop("SONAR_MODEL_ROUTE", None)
    from unittest.mock import patch
    from types import SimpleNamespace
    from agents.a3_cad import agent as mod
    from agents.a4_validation.agent import A4Agent
    from cad_engine import recipe
    from docgen.export_docx import export_session_docx, _towfish_inputs
    from ir_contract import validate_ir
    from solver import standards
    from storage import cache
    import llm.adapter

    source = root / "output/agent-graphrag"
    ir2file = source / "towfish-scoped-delivery.json"
    from agents.a2_scheme.agent import A2Agent
    from agents.a5_knowledge.agent import A5Agent
    from solver.parameter_policy import cad_input
    import copy

    def load(file):
        return json.loads(file.read_text(encoding="utf-8"))

    def replay(record, objectives=None):
        ir1 = copy.deepcopy(record["ir1"])
        if objectives is not None:
            ir1["objectives"].extend(objectives)
            resolved = {o["dimension"] for o in objectives}
            ir1["missing_items"] = [
                m for m in ir1["missing_items"] if m not in resolved
            ]
        validate_ir("IR1", ir1)
        # The archived model answers are fixed. Only business logic is being compared.
        answers = iter(
            c["answer"]
            for c in record["calls"]
            if c["phase"] in ("extract", "document")
        )
        ir2 = A2Agent(SimpleNamespace(chat=lambda *a, **kw: next(answers))).run(ir1)
        assert "降级模式" not in ir2["design_document"][:30]
        return ir2

    ir2 = replay(load(ir2file))
    validate_ir("IR2", ir2)
    path = root / "scripts/recipes/towfish_recipe.py"
    src = path.read_text(encoding="utf-8")
    schema, _ = recipe.parse_recipe(src, origin=path.name)
    assert ir2["device_type"] in schema["sonar_types"]
    bound, missing, mapping = recipe.check_coverage_full(schema, ir2["parameters"])
    assert not missing and len(bound) == 13
    assert all(
        p.get("source_ref") == "IR1.objectives"
        for p in ir2["parameters"]
        if p["id"] in mapping.values()
    )
    print("IR2 passed, user fields", len(bound), "device", ir2["device_type"])
    probeFile = source / "probe-probe-delivery.json"
    data = load(probeFile)
    probe = replay(data)
    probe_values, probe_missing, probe_ids = recipe.check_coverage_full(
        schema, probe["parameters"]
    )
    print(
        "diagnostic no extra approvals, binder:",
        probe_values,
        "missing",
        len(probe_missing),
    )
    assert len(probe_ids) == 1 and len(probe_missing) == 12
    candidates = [p for p in probe["parameters"] if p["usage_state"] == "reference"]
    assert len(candidates) == 2
    review = [
        dict(dimension=p["name"], value=f"{p['value']} {p['unit']}", explicit=True)
        for p in candidates
    ]
    after = replay(data, review)
    post, remaining, _ = recipe.check_coverage_full(schema, after["parameters"])
    assert len(post) == 3 and len(remaining) == 10
    print("Simulated acceptance of two inputs", post, "still missing", len(remaining))
    for cand in candidates:
        assert cand["name"] not in str(A5Agent().run(None, probe))
    assert len(ir2["parameter_reviews"]) == 8
    mixed = copy.deepcopy(ir2)
    for v in mixed["parameters"]:
        if v["name"] in ("首锥长度", "尾锥长度"):
            v.update(source_type="case", source_ref="probe#test")
    v, m, _ = recipe.check_coverage_full(schema, mixed["parameters"])
    print("2 simulated candidates", len(v), "confirmed", m)
    assert len(m) == 2 and len(v) == 11
    assert "首锥长度" not in cad_input(mixed)["design_document"]

    def digest(data):
        return hashlib.sha256(data).hexdigest()

    ref = dict(
        ref_id=schema["ref_id"],
        file=path.name,
        sha256=digest(path.read_bytes()),
        grade="exact_type",
        kind="recipe",
    )
    local = {}

    def save(sid, step, script):
        local["step"] = step.read_bytes()
        local["path"] = step
        local["script"] = script.encode("utf-8")
        return tuple(
            dict(bucket=b, object_key="offline/" + k, sha256=digest(local[k]))
            for k, b in [("step", "step-models"), ("script", "cad-scripts")]
        )

    with tempfile.TemporaryDirectory(prefix="sonarcad_check_") as scratch:
        tempfile.tempdir = scratch
        with (
            patch.object(
                llm.adapter, "active_provider", side_effect=RuntimeError("offline")
            ),
            patch.object(cache, "get_json", return_value=None),
            patch.object(cache, "set_json", return_value=True),
            patch.object(mod, "_upload_artifacts", save),
            patch.object(mod._cfg, "CAD_VISION_CHECK", False),
            patch.object(standards, "load_enabled_standards", return_value=[]),
        ):
            agent = mod.A3Agent(llm=None, fix_max_rounds=0, execute_timeout_s=125)
            agent._ref_service = SimpleNamespace(
                select_reference=lambda *args, **kwargs: (src, ref),
                last_reason="offline_selected",
            )
            ir3 = agent.run("offline-replay", ir2)
            geo = ir3["geometry_summary"]
            print("IR3", geo)
            assert geo["source"] == "extracted"
            import cadquery as cq

            solids = cq.importers.importStep(str(local["path"])).solids().vals()
            assert len(solids) == 1 and solids[0].isValid()
            bb = solids[0].BoundingBox()
            exact = [bb.xlen, bb.ylen, bb.zlen]
            print("STEP exact", exact)
            assert all(
                abs(g - e) < 0.05 for g, e in zip(exact, [1450, 300, 200], strict=True)
            )
            assert _towfish_inputs(ir3) == bound
            ir4 = A4Agent().run(ir2, ir3)
            assert ir4["coverage"]["checked"] == 11 and ir4["overall"] == "incomplete"
            print(
                "IR4",
                ir4["overall"],
                ir4.get("coverage"),
                collections.Counter(
                    (r["severity"], r["constraint_id"]) for r in ir4["issues"]
                ),
            )
            result = export_session_docx(
                {
                    "id": "offline-replay",
                    "project_name": "离线复核 · 未经审批",
                    "title": "拖鱼方案回放（工作稿）",
                },
                ir2,
                ir3,
                ir4,
                1,
            )
            with zipfile.ZipFile(io.BytesIO(result)) as z:
                assert z.testzip() is None
                xml = z.read("word/document.xml").decode()
                assert all(s in xml for s in ["工作稿", "1450 mm", "主体外径 200 mm"])
            print(
                "Word draft",
                len(result),
                "bytes, contains expected dimensions and draft label",
            )
            import docx

            doc = docx.Document(io.BytesIO(result))
            tbl = next(t for t in doc.tables if t.rows[0].cells[-1].text == "使用状态")
            labels = collections.Counter(r.cells[-1].text for r in tbl.rows[1:])
            print("Word parameter status", labels)
            assert labels == {"未核实": 8, "需求指定": 13}
            if not args.save:
                print(
                    "Passed without saving. Use --save NEW_DIRECTORY to keep the artifacts."
                )
                sys.exit(0)
            out = args.save
            out.mkdir(exist_ok=False)
            for file, val in [
                ("towfish.step", local["step"]),
                ("towfish-draft.docx", result),
            ]:
                (out / file).write_bytes(val)
            (out / "check.json").write_text(
                json.dumps(
                    dict(
                        scope="Offline replay from archived GraphRAG IR1 and model responses. Explicit local recipe. No network, model, UI, approval, DB, PDF or MinIO. Built-in checks only.",
                        probe_sha256=digest(probeFile.read_bytes()),
                        probe_before=probe_values,
                        probe_after_simulation=post,
                        probe_still_missing=remaining,
                        word_states=labels,
                        probe_confirmed=len(probe_ids),
                        probe_missing=len(probe_missing),
                        simulated_missing=m,
                        input=ir2file.name,
                        input_sha256=digest(ir2file.read_bytes()),
                        recipe_sha256=ref["sha256"],
                        step_sha256=digest(local["step"]),
                        docx_sha256=digest(result),
                        inputs=bound,
                        step_bbox_mm=exact,
                        geometry=geo,
                        validation=ir4,
                    ),
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            print("Verified artifacts saved", out)


if __name__ == "__main__":
    main()
