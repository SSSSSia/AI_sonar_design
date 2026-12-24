"""SonarCAD 双版本业务验收。默认只跑受控用例，不会启动模型或容器。"""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "py-engine"
sys.path.insert(0, str(ENGINE))


def isolate_child_processes():
    """Keep private Ollama runners attached to this CLI even after its server exits."""
    if os.name != "nt":
        raise RuntimeError("本机生成入口要求 Windows")
    import ctypes as c
    from ctypes import wintypes as w

    class Limits(c.Structure):
        _fields_ = [("per_process", c.c_longlong), ("per_job", c.c_longlong), ("flags", w.DWORD),
                    ("min_ws", c.c_size_t), ("max_ws", c.c_size_t), ("active", w.DWORD),
                    ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]

    class Extended(c.Structure):
        _fields_ = [("limits", Limits), ("io", c.c_ulonglong * 6), ("memory", c.c_size_t * 4)]

    api = c.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.restype = w.HANDLE
    api.GetCurrentProcess.restype = w.HANDLE
    api.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    api.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    job = api.CreateJobObjectW(None, None)
    data = Extended()
    data.limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (job and api.SetInformationJobObject(job, 9, c.byref(data), c.sizeof(data)) and
            api.AssignProcessToJobObject(job, api.GetCurrentProcess())):
        raise c.WinError(c.get_last_error())
    # Unnamed, non-inheritable handle stays open until this dedicated CLI process exits.


def with_history(action, directory):
    """即使得分下降也导出对比表，保留原有的非零退出状态。"""
    from agent_history import archive_run
    def save():
        if directory.name.startswith("agent-paired-") and (directory / "result.json").is_file():
            for table in archive_run(directory):
                print("面试对照表", table)
    try:
        action()
    except SystemExit:
        save()
        raise
    save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", choices=("check", "verify", "live", "score", "repair", "scheme"), default="check")
    parser.add_argument("--run", default="agent-paired", help="本次本地生成的目录名，限定在 output 下")
    args = parser.parse_args()
    if args.action == "check":
        return subprocess.call([sys.executable, "-B", "-X", "utf8", "-m", "pytest", "-q", "--tb=short",
                                "-p", "no:cacheprovider", "tests/test_eval_metrics.py", "tests/test_eval_cad.py",
                                "tests/test_eval_replay.py", "tests/test_step_probe.py"],
                               env=dict(os.environ, SONAR_EVAL_TEST_DOCKER="0"), cwd=ENGINE)
    from agent_eval import report
    if args.action == "verify":
        report.main("verify")
        return 0
    from agent_eval import live
    directory = (ROOT / "output" / args.run).resolve()
    if directory.parent != (ROOT / "output").resolve() or not directory.name.startswith("agent-paired"):
        parser.error("评测目录名必须以 agent-paired 开头且在 output 直属目录下")
    live.OUT = directory
    # T19.7 is a local acceptance driver. The archived literal avoids a dependency on its source code.
    if not (ROOT / "_t197_final_flow.py").is_file() and report.ARCHIVE.is_file():
        literal = live.literal
        frozen = report.read(report.ARCHIVE)["briefs"]["towfish"]
        live.literal = lambda path, field: (frozen if (path, field) == ("_t197_final_flow.py", "REQUIREMENT")
                                            else literal(path, field))
    if args.action == "scheme":
        isolate_child_processes()
        from agent_eval import plan_replay
        with_history(plan_replay.main, directory)
        return 0
    if args.action in ("live", "repair"):
        isolate_child_processes()
        if args.action == "live":
            live.main()
        else:
            from agent_eval import repair
            repair.run()
    else:
        with_history(lambda: report.main("score"), directory)
    return 0


if __name__ == "__main__":
    sys.exit(main())
