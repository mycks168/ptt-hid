"""HID 生成プロジェクトの独立配置を検証する。"""

from __future__ import annotations

import os
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import install


def test_layout(tmp_path: Path) -> None:
    """設定を保持し、HID 生成コードと専用ユニットだけを配置する。"""
    with pytest.raises(ValueError):
        install.install(tmp_path, None)
    install.install(tmp_path, install.SOURCE / "config.example.toml")
    config = tmp_path / "etc/ptt-hid/config.toml"
    config.write_text("preserved")
    install.install(tmp_path, None)
    assert config.read_text() == "preserved"
    assert (tmp_path / "etc/systemd/system/ptt-hid.service").read_text() == install.UNIT
    assert sorted(p.name for p in (tmp_path / "opt/ptt-hid").iterdir()) == ["ptt_hid.py"]


def test_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """他のサービスを操作せず自分のサービスを登録する。"""
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    copier = MagicMock()
    runner = MagicMock()
    monkeypatch.setattr(install, "install", copier)
    monkeypatch.setattr(subprocess, "run", runner)
    install.main(["--config", "config.local.toml"])
    copier.assert_called_once_with(Path("/"), Path("config.local.toml"))
    assert runner.call_args.args[0] == ["systemctl", "enable", "ptt-hid.service"]


@pytest.mark.parametrize("error", [ValueError("configuration"), FileNotFoundError("file")])
def test_invalid_configuration(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    """初回設定の指定漏れとファイル不在を報告する。"""
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(install, "install", MagicMock(side_effect=error))
    with pytest.raises(SystemExit):
        install.main([])


def test_unprivileged(monkeypatch: pytest.MonkeyPatch) -> None:
    """権限不足で変更を開始しない。"""
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    with pytest.raises(SystemExit):
        install.main([])


def test_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """単独の配布ファイルとして起動できる。"""
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(sys, "argv", ["install.py"])
    with pytest.raises(SystemExit):
        runpy.run_path("install.py", run_name="__main__")
