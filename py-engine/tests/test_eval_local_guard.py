"""Test only the launch guards. No models, subprocesses, databases or network."""
import importlib.util
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent_eval import graph_scoped, local_guard


def _live_serve():
    # Avoid loading production agents, configuration or optional CAD dependencies.
    spec = importlib.util.spec_from_file_location(
        "agent_eval._guard_test_live", Path(local_guard.__file__).with_name("live.py")
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        "agents.a1_requirement.agent": SimpleNamespace(A1Agent=object),
        "agents.a2_scheme.agent": SimpleNamespace(A2Agent=object),
        "kb.bm25": SimpleNamespace(Bm25Index=object),
        "knowledge.service": SimpleNamespace(RetrievalResult=object),
        "agent_eval.cad": SimpleNamespace(),
    }):
        spec.loader.exec_module(module)
    return module.serve


class LocalGuardTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(local_guard, "platform", "win32"))
        self.env = {"SystemRoot": r"C:\Windows", "SONAR_EVAL_ALLOW_LOCAL_OLLAMA": "1"}
        self.enterContext(patch.object(local_guard, "os", SimpleNamespace(
            environ=self.env, path=local_guard.os.path
        )))
        self.run = self.enterContext(patch("subprocess.run"))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("unexpected process")))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("unexpected socket")))
        self.clean = '"python.exe","412","Console","1","12,312 K"\r\n'
        self.run.return_value = SimpleNamespace(stdout=self.clean, stderr="")

    def test_disabled_before_any_probe_or_setup(self):
        for flag in (None, "", "true", "0"):
            if flag is None:
                self.env.pop("SONAR_EVAL_ALLOW_LOCAL_OLLAMA")
            else:
                self.env["SONAR_EVAL_ALLOW_LOCAL_OLLAMA"] = flag
            for service in (_live_serve(), graph_scoped.cpu_client):
                with self.assertRaisesRegex(local_guard.LocalOllamaBlocked, "SONAR_EVAL_ALLOW_LOCAL_OLLAMA"):
                    with service():
                        self.fail("service started")
            with self.assertRaises(local_guard.LocalOllamaBlocked):
                graph_scoped.setup()
        self.run.assert_not_called()

    def test_docker_processes_block_both_services_even_with_opt_in(self):
        for image in ("Docker Desktop.exe", "com.docker.backend.exe", "COM.DOCKER.SERVICE.EXE",
                      "dockerd.exe", "docker.exe", "docker-proxy.exe"):
            self.run.return_value.stdout = self.clean + f'"{image}","56","Services","0","498 K"\r\n'
            for service in (_live_serve(), graph_scoped.cpu_client):
                with self.subTest(image=image, service=service.__name__):
                    with self.assertRaisesRegex(local_guard.LocalOllamaBlocked, "检测到 Docker"):
                        with service():
                            self.fail("service started")

    def test_missing_or_failed_process_list_blocks_launch(self):
        for error in (FileNotFoundError(), PermissionError(), subprocess.TimeoutExpired("tasklist", 5),
                      subprocess.CalledProcessError(1, "tasklist")):
            self.run.side_effect = error
            with self.assertRaisesRegex(local_guard.LocalOllamaBlocked, "无法确认"):
                local_guard.require_local_ollama()

    def test_empty_or_malformed_process_list_blocks_launch(self):
        for output in ("", "Access denied", self.clean + '"partial', '"app","?","Console","1","1 K"'):
            self.run.return_value.stdout = output
            with self.assertRaisesRegex(local_guard.LocalOllamaBlocked, "无法确认"):
                local_guard.require_local_ollama()

    def test_explicit_opt_in_and_clean_process_list_pass_preflight_only(self):
        local_guard.require_local_ollama()
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0][1:], ["/FO", "CSV", "/NH"])
        self.assertTrue(self.run.call_args.kwargs["check"])
        self.assertLessEqual(self.run.call_args.kwargs["timeout"], 5)
