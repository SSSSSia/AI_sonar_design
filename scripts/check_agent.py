"""从演示工程根目录执行 python -B scripts/check_agent.py 。只运行固定离线用例。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PYTEST_CASES = (
    "tests/test_kb_cleanup.py",
    "tests/test_project_access.py",
    "tests/test_stage_delivery.py",
    "tests/test_retrieval_guardrails.py",
    "tests/test_cad_revision.py",
    "tests/test_cad_execution.py",
    "tests/test_parameter_policy.py",
    "tests/test_t115_docx.py",
    "tests/test_live_towfish_report.py",
    "tests/test_t21_a4.py",
    "tests/test_t113_e1.py",
    "tests/test_t122_forward.py",
    "tests/test_t142_proposal_correctness.py",
    "tests/test_t144_checkstate.py",
    "tests/test_t148_misc.py::test_case16_llm_candidates_exclude_error_params",
    "tests/test_t148_misc.py::test_a5_candidates_bind_source_refs",
    "tests/test_t23_a5.py",
    "tests/test_towfish_mapping.py",
    "tests/test_t74_a4_numeric.py",
    "tests/test_t155_thickness.py",
    "tests/test_business_route.py",
    "tests/test_startup_guard.py",
    "tests/test_lite_results.py",
    "tests/test_t121_backoff.py",
    "tests/test_design_memory.py",
    "tests/test_context_budget.py",
    "tests/test_a3_step_feedback.py",
    "tests/test_a3_delivery.py",
    "tests/test_t145_artifacts.py",
    "tests/test_agent_trace.py",
    "tests/test_task_memory.py",
    "tests/test_cad_prompt_context.py",
    "tests/test_t151_injection.py",
    "tests/test_a1_retrieval_loop.py",
    "tests/test_t13_a1.py",
    "tests/test_t63_session_kb.py::TestA1AgentKbIds",
    "tests/test_t185_image_input.py::TestA1Attachments",
    "tests/test_t193_device_type.py::TestA1DeviceType",
    "tests/test_design_consistency.py",
    "tests/test_t96_cache.py::test_kb_query_cache_skips_text_level",
    "tests/test_ir_contracts.py::test_ir1_structure",
    "tests/test_ir_contracts.py::test_ir1_device_type_forms",
    "tests/test_a2_evidence.py",
    "tests/test_a2_scoped_dimension.py",
    "tests/test_graphrag_sources.py",
    "tests/test_t143_units.py",
    "tests/test_t147_deps.py",
    "tests/test_cad_plan.py",
    "tests/test_t196_attempt_key.py::TestCacheKeyAttempt",
    "tests/test_t196_attempt_key.py::TestAgentPassthrough",
    "tests/test_cad_resampling.py",
    "tests/test_review_routing.py",
    "tests/test_t123_ir1.py",
    "tests/test_workflow_callback.py",
    "tests/test_review_bound_worker.py",
    "tests/test_agent_evidence_flow.py",
    "tests/test_eval_local_guard.py",
    "tests/test_eval_graph_cloud.py",
    "tests/test_eval_metrics.py",
    "tests/test_eval_replay.py",
    "tests/test_eval_cad.py",
)
JAVA_CASES = "OutboxDispatchTest,SessionVisibilityTest,IrSnapshotVersionTest,TraceControllerTest,DesignerPreferencesControllerTest,ProjectMemoryServiceTest,SessionControllerAttachmentValidationTest,ReviewServiceDecisionTest,ReviewServiceComboTest,SessionGateDispatchTest,PipelineStateMachineTest"


def check(path: Path, *args: str) -> None:
    print(f"\n[{path.name}] {args[0]} {args[1]}", flush=True)
    env = os.environ.copy()
    if path.name == "py-engine":
        # Offline checks must never discover the developer DB or wait on its sockets.
        # libpq rejects an unknown option before making any network connection.
        env.update(DATABASE_URL="postgresql://localhost/offline?sonar_offline=1",
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONUTF8="1")
    if path.name == "py-engine" and "pytest" in args and os.name == "nt":
        # Long Windows profile paths break the simulated object store in CAD tests.
        with tempfile.TemporaryDirectory(prefix=".check-", dir=path, ignore_cleanup_errors=True) as short:
            result = subprocess.run([*args, "--basetemp=" + str(Path(short) / "tmp")], cwd=path, env=env)
    else:
        result = subprocess.run(args, cwd=path, env=env)
    if result.returncode:
        raise SystemExit(result.returncode)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="同时测 workflow 和前端，要求本机已有 Maven 和前端依赖")
    parser.add_argument("--pi", action="store_true", help="运行可选 Pi 离线回放，需先在 scripts/pi-replay 内 npm ci")
    parser.add_argument("--postgres", action="store_true", help="本机临时表，需 POSTGRES_* 与 Maven，含 Java 到 Python 的记忆联测")
    parser.add_argument("--geometry", action="store_true", help="本机 CadQuery 真实导出和回读，无模型调用")
    parser.add_argument("--trace", action="store_true", help="隔离进程运行可选 OpenTelemetry 回放，检查父子关系和隐私")
    options = parser.parse_args()
    if options.postgres and not os.getenv("POSTGRES_PASSWORD"):
        parser.error("--postgres 需将本机 POSTGRES_PASSWORD 传给当前进程")
    if options.pi:
        check(ROOT / "scripts/pi-replay", "node", "--test", "replay.test.mjs")
    engine = ROOT / "py-engine"
    check(engine, sys.executable, "-B", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", *PYTEST_CASES)
    check(engine, sys.executable, "-B", "-m", "agent_eval.memory_replay")
    check(engine, sys.executable, "-B", "-m", "agent_eval.context_replay")
    probe = subprocess.check_output([sys.executable, "-B", "-m", "services.review_routing"], cwd=engine)
    report, = json.loads(probe)["results"]
    keys = ("method", "n", "hits", "wrong_auto", "errors")
    summary = {k:report[k] for k in keys}
    print("Review routing (synthetic):", summary, flush=True)
    if report["n"] != 12 or report["hits"] < 11 or report["wrong_auto"] or report["errors"]:
        raise SystemExit("Review routing regression. Inspect python -m services.review_routing.")
    if options.trace:
        check(engine, sys.executable, "-B", "-m", "agent_eval.trace_replay")
    if options.geometry:
        check(engine, sys.executable, "-B", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
              "tests/test_a3_step_real.py", "tests/test_towfish_profiles.py")
    if options.postgres:
        mvn = shutil.which("mvn.cmd" if os.name == "nt" else "mvn")
        if not mvn:
            raise SystemExit("Missing Maven")
        pg = dict(os.environ, SONAR_CHECK_TEMP_PG="1", POSTGRES_HOST="localhost", SONAR_CHECK_MEMORY_HANDOFF="1")
        subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
                        "tests/test_a3_delivery_temp_pg.py"], env=pg, cwd=engine, check=True)
        subprocess.run([mvn, "-o", "-pl", "workflow",
                        "-Dtest=ProjectMemoryTempPgTest,DesignerPreferencesTempPgTest", "test", "-B", "-ntp"],
                       env=pg, cwd=ROOT / "java-platform", check=True)
    if options.full:
        suffix = ".cmd" if os.name == "nt" else ""
        mvn, npm = (shutil.which(command + suffix) for command in ("mvn", "npm"))
        frontend = ROOT / "frontend"
        compiler = frontend / "node_modules" / ".bin" / ("tsc"+suffix)
        if not (mvn and npm and compiler.is_file()):
            raise SystemExit("Missing Maven, npm or local TypeScript compiler.")
        # 只执行 test。演示进程运行时，package 可能覆盖正在使用的 Spring Boot 文件。
        check(ROOT / "java-platform", mvn, "-o", "-f", "app/pom.xml", "test", "-B", "-ntp")
        check(ROOT / "java-platform", mvn, "-o", "-pl", "workflow", "-Dtest=" + JAVA_CASES, "test", "-B", "-ntp")
        check(ROOT / "java-platform", mvn, "-o", "-pl", "notify", "-Dtest=SessionWebSocketAccessTest,NotificationApiTest,NotifyIntegrationTest", "test", "-B", "-ntp")
        check(frontend, str(compiler), "--noEmit", "--pretty", "false")
        check(frontend, npm, "test", "--", "--maxWorkers=2", "--minWorkers=1")
    print("Agent regression checks passed.")


if __name__ == "__main__":
    main()
