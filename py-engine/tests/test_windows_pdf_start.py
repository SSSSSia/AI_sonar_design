"""Windows launcher tests: never use Docker or network during unit tests."""
import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

if sys.platform != "win32":
    pytest.skip("Windows host launcher only", allow_module_level=True)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import start_stack as stack


@pytest.fixture
def pdf(monkeypatch):
    monkeypatch.setenv("DOCGEN_PDF_ENDPOINT", "")
    monkeypatch.delenv("DOCGEN_PDF_ENDPOINT")
    monkeypatch.delenv("GOTENBERG_PORT", raising=False)
    monkeypatch.setattr(stack, "listening", lambda _: False)
    monkeypatch.setattr(stack.HTTP, "open", lambda *_a, **_k: io.BytesIO(b'{"status":"up"}'))
    calls = []
    monkeypatch.setattr(stack, "run", lambda args, *a: calls.append(args) or SimpleNamespace(returncode=1))
    return calls


def test_external_endpoint_takes_precedence(pdf, monkeypatch):
    monkeypatch.setenv("DOCGEN_PDF_ENDPOINT", "http://external.local:3000")
    stack.configure_pdf()
    assert not pdf
    assert stack.os.environ["DOCGEN_PDF_ENDPOINT"] == "http://external.local:3000"


def test_missing_image_and_check_do_not_require_pdf(pdf):
    stack.configure_pdf(start=False)
    assert len(pdf) == 1 and "inspect" in pdf[0]
    stack.configure_pdf()
    assert pdf[-1][-4:] == ["--pull", "never", "--no-build", "gotenberg"]
    assert "--no-recreate" in pdf[-1] and "--no-deps" in pdf[-1]
    assert "DOCGEN_PDF_ENDPOINT" not in stack.os.environ


@pytest.mark.parametrize("owner,ip", [("other", "127.0.0.1"), ("sonarcad", "0.0.0.0"), ("sonarcad", "127.0.0.1")])
def test_only_own_loopback_service_is_reused(pdf, monkeypatch, owner, ip):
    data = owner + ' gotenberg running {"3000/tcp":[{"HostIp":"' + ip + '","HostPort":"3010"}]}'
    monkeypatch.setattr(stack, "run", lambda args, *a: pdf.append(args) or SimpleNamespace(returncode=0, stdout=data))
    stack.configure_pdf()
    assert len(pdf) == 1 and "inspect" in pdf[0]
    expected = "http://127.0.0.1:3010" if (owner, ip) == ("sonarcad", "127.0.0.1") else None
    assert stack.os.environ.get("DOCGEN_PDF_ENDPOINT") == expected
