# -*- coding: utf-8 -*-
"""插件 import 图完整性测试（无 FreeCAD 环境）。

本机没有 FreeCAD/PySide，但包内模块顶层 import FreeCAD/Part/QtCore 等——
用最小桩模块替身后逐个导入 sonarlink 全部模块，抓 import 路径错改/
漏改（如包化重排后的残留平铺路径、迁移残留的旧包前缀）。

注意只能抓"import 期"错误；函数内局部 import 的坏路径由
test_platform_client 的协议链路 + README 真机清单兜底。
"""

from __future__ import annotations

import importlib
import pkgutil
import sys
import types

import pytest


class _Signal:
    """Qt Signal 桩：类属性赋值/连接都不炸。"""

    def __init__(self, *a, **k):
        pass

    def __get__(self, obj, owner=None):
        return self

    def connect(self, *a, **k):
        pass

    emit = connect
    disconnect = connect


class _QThread:
    def __init__(self, parent=None):
        self._parent = parent


class _QDockWidget:
    def __init__(self, *a, **k):
        pass


def _module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


_STUBS = {
    "FreeCAD": lambda: _module("FreeCAD"),
    "FreeCADGui": lambda: _module("FreeCADGui"),
    "Part": lambda: _module("Part"),
    "Import": lambda: _module("Import"),
    # 插件经 PySide6 导入 Qt（FreeCAD 1.1 无裸名 QtCore/QtWidgets，真机实测）
    "PySide6": lambda: _module("PySide6",
                               QtCore=_module("QtCore", Signal=_Signal, QThread=_QThread,
                                              QTimer=_QThread, Qt=_module("Qt")),
                               QtGui=_module("QtGui"),
                               QtWidgets=_module("QtWidgets", QDockWidget=_QDockWidget,
                                                 QWidget=_QDockWidget)),
}


@pytest.fixture()
def fake_freecad_env():
    added = {}
    for name, factory in _STUBS.items():
        if name not in sys.modules:
            sys.modules[name] = factory()
            added[name] = True
    import sonarlink  # 包已在 sys.path（测试以 SonarCADLink 为 PYTHONPATH 运行）

    mods_before = {m for m in list(sys.modules) if m == "sonarlink" or m.startswith("sonarlink.")}
    yield
    # 卸载本次导入的 sonarlink 模块，避免桩环境泄漏到其他测试
    for m in list(sys.modules):
        if (m == "sonarlink" or m.startswith("sonarlink.")) and m not in mods_before:
            del sys.modules[m]
    for name in added:
        del sys.modules[name]


def test_all_sonarlink_modules_import(fake_freecad_env):
    import sonarlink

    names = [m.name for m in pkgutil.walk_packages(sonarlink.__path__, "sonarlink.")]
    assert names, "sonarlink 包为空？"
    for name in names:
        importlib.import_module(name)


def test_old_tune_or_wrong_document_cannot_execute_edit(fake_freecad_env, monkeypatch):
    from unittest.mock import Mock
    from sonarlink.ui import panel

    worker, execute = Mock(), Mock(return_value={"ok": True})
    obj = types.SimpleNamespace(_worker=worker, _tune_id="new", _round_no=2,
                                _latest_version=3, _append_note=lambda *_: None)
    doc = types.SimpleNamespace(Name="SonarModel")
    monkeypatch.setattr(panel.FreeCAD, "ActiveDocument", doc, raising=False)
    monkeypatch.setattr(panel.executor, "execute_edit", execute)
    call = dict(tune_id="new", round_no=2, call_id=9, name="execute_edit_code", args={"code": "edit"})
    panel.AgentPanel._on_tool_call(obj, {**call, "tune_id": "old"})
    panel.AgentPanel._on_tool_call(obj, {**call, "round_no": 1})
    doc.Name = "Unrelated"
    panel.AgentPanel._on_tool_call(obj, call)
    execute.assert_not_called()
    doc.Name = "SonarModel"
    panel.AgentPanel._on_tool_call(obj, call)
    execute.assert_called_once_with("edit")


def test_download_verifies_step_before_import(fake_freecad_env, monkeypatch):
    import hashlib
    from pathlib import Path
    from unittest.mock import Mock
    from sonarlink.ui import panel

    client = Mock()
    ctx = {"step_url": "mock", "sha256": hashlib.sha256(b"valid").hexdigest(), "version": 7}
    client.get_context.return_value = ctx
    obj = types.SimpleNamespace(_tune_id="t", _client=client, _latest_version=None,
                                _append_note=lambda *_: None, _update_tune_status=lambda *_: None)
    monkeypatch.setattr(panel.FreeCAD, "listDocuments", lambda: {}, raising=False)
    monkeypatch.setattr(panel.QtWidgets, "QMessageBox", Mock(), raising=False)
    importer = Mock(return_value="SonarModel")
    monkeypatch.setattr(panel.executor, "import_step", importer)
    client.download_to.side_effect = lambda _, dest: Path(dest).write_bytes(b"wrong")
    assert not panel.AgentPanel._pull_model(obj)
    importer.assert_not_called()
    assert obj._latest_version is None
    client.download_to.side_effect = lambda _, dest: Path(dest).write_bytes(b"valid")
    assert panel.AgentPanel._pull_model(obj)
    importer.assert_called_once()
    assert obj._latest_version == 7 and not Path(importer.call_args.args[0]).exists()
