"""仮想 USB HID の定義と GPIO からのレポート生成を検証する。"""

from __future__ import annotations

import errno
import os
import runpy
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import ptt_hid as ptt


def test_debounce_and_double_press() -> None:
    """チャタリングだけを除き、二回の解放をまとめない。"""
    button = ptt.Debouncer()
    samples = [
        (False, 0),
        (True, 0.010),
        (False, 0.015),
        (True, 0.020),
        (True, 0.045),
        (False, 0.060),
        (False, 0.085),
        (True, 0.100),
        (True, 0.125),
        (False, 0.150),
        (False, 0.175),
    ]
    assert [button.update(value, now) for value, now in samples] == [
        False,
        False,
        False,
        False,
        True,
        True,
        False,
        False,
        True,
        True,
        False,
    ]


def test_gadget_definition(tmp_path: Path) -> None:
    """USB ID、レポート記述子、構成リンク、仮想 UDC の指定を検証する。"""
    (tmp_path / "usb_gadget").mkdir()
    ptt.create_gadget(tmp_path, "test-udc.0")
    gadget = tmp_path / "usb_gadget/ptt_hid"
    assert (gadget / "idVendor").read_text().strip() == "0x1209"
    assert (gadget / "idProduct").read_text().strip() == "0x0001"
    assert (gadget / "functions/hid.ptt/report_length").read_text().strip() == "8"
    assert (gadget / "functions/hid.ptt/report_desc").read_bytes() == ptt.REPORT_DESCRIPTOR
    assert (gadget / "configs/c.1/hid.ptt").resolve() == gadget / "functions/hid.ptt"
    assert (gadget / "UDC").read_text().strip() == "test-udc.0"
    ptt.create_gadget(tmp_path, "test-udc.0")
    with pytest.raises(RuntimeError, match="別の UDC"):
        ptt.create_gadget(tmp_path, "different")
    (gadget / "functions/hid.ptt/report_desc").write_bytes(b"invalid")
    with pytest.raises(RuntimeError, match="記述子"):
        ptt.create_gadget(tmp_path, "test-udc.0")


@pytest.mark.parametrize("mounted", [False, True])
def test_setup(monkeypatch: pytest.MonkeyPatch, mounted: bool) -> None:
    """必要なモジュールをロードし、未マウントの場合だけ ConfigFS をマウントする。"""
    command = MagicMock()
    gadget = MagicMock()
    monkeypatch.setattr(subprocess, "run", command)
    monkeypatch.setattr(os.path, "ismount", lambda _path: mounted)
    monkeypatch.setattr(ptt, "create_gadget", gadget)
    monkeypatch.setattr(ptt, "select_udc", lambda _requested: "test-udc.0")
    ptt.setup()
    assert command.call_count == (2 if mounted else 3)
    assert command.call_args_list[1].args[0] == ["modprobe", "usb_f_hid"]
    gadget.assert_called_once_with(ptt.CONFIGFS, "test-udc.0")


def test_binary_reports(tmp_path: Path) -> None:
    """Linux KEY_F13 の値ではなく HID Usage 0x68 を 8 バイトで書く。"""
    path = tmp_path / "reports"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        assert ptt.write_report(fd, True)
        assert ptt.write_report(fd, False)
    finally:
        os.close(fd)
    assert path.read_bytes() == b"\x00\x00\x68\x00\x00\x00\x00\x00" + bytes(8)


@pytest.mark.parametrize("code", [errno.EAGAIN, errno.ESHUTDOWN, errno.ENODEV, errno.EPIPE])
def test_disconnected_write(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    """ホスト不在時に監視ループを止めず再試行可能にする。"""
    monkeypatch.setattr(os, "write", MagicMock(side_effect=OSError(code, "not ready")))
    assert ptt.write_report(42, True) is False


def test_failed_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """恒久的な書き込みエラーを隠さない。"""
    monkeypatch.setattr(os, "write", MagicMock(side_effect=OSError(errno.EACCES, "denied")))
    with pytest.raises(OSError):
        ptt.write_report(42, False)
    monkeypatch.setattr(os, "write", MagicMock(return_value=2))
    with pytest.raises(RuntimeError, match="途中"):
        ptt.write_report(42, False)


@pytest.mark.parametrize("release_ok", [True, False])
def test_forward(monkeypatch: pytest.MonkeyPatch, release_ok: bool) -> None:
    """レポートの再試行・押下・解放・周期更新・終了時解放を検証する。"""
    monkeypatch.setattr(
        time, "monotonic", MagicMock(side_effect=[0, 0, 0.005, 0.030, 0.040, 0.065, 0.070, 0.320])
    )
    monkeypatch.setattr(time, "sleep", MagicMock(side_effect=[None] * 6 + [KeyboardInterrupt()]))
    button = MagicMock(side_effect=[False, True, True, False, False, False, False])
    writer = MagicMock(side_effect=[False, True, True, True, True, release_ok])
    monkeypatch.setattr(ptt, "write_report", writer)
    with pytest.raises(KeyboardInterrupt):
        ptt.forward(42, button)
    assert [call.args[1] for call in writer.call_args_list] == [False, False, True, False, False, False]


def test_gpio_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """GPIO17 のプルアップ入力と非同期 HID 書き込みを結び付ける。"""
    import gpiod
    from gpiod.line import Value

    request = MagicMock(get_value=MagicMock(side_effect=[Value.ACTIVE, Value.INACTIVE]))
    factory = MagicMock()
    factory.return_value.__enter__.return_value = request
    monkeypatch.setattr(gpiod, "request_lines", factory)
    opener = MagicMock(return_value=42)
    closer = MagicMock()
    monkeypatch.setattr(os, "open", opener)
    monkeypatch.setattr(os, "close", closer)

    def inspect(fd: int, pressed: object) -> None:
        """GPIO の論理値と終了経路を確かめる。"""
        assert fd == 42
        assert callable(pressed)
        assert pressed() is True
        assert pressed() is False
        raise KeyboardInterrupt

    monkeypatch.setattr(ptt, "forward", inspect)
    with pytest.raises(KeyboardInterrupt):
        ptt.run("/dev/gpiochip0", 17, "/dev/hidg0")
    settings = factory.call_args.kwargs["config"][17]
    assert settings.active_low is True
    assert settings.bias == gpiod.line.Bias.PULL_UP
    opener.assert_called_once_with("/dev/hidg0", os.O_WRONLY | os.O_NONBLOCK)
    closer.assert_called_once_with(42)


@pytest.mark.parametrize("action", ["setup", "run"])
def test_cli(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    """端末上の処理だけが CLI から起動される。"""
    operation = MagicMock(side_effect=KeyboardInterrupt())
    monkeypatch.setattr(ptt, action, operation)
    monkeypatch.setattr(signal, "signal", MagicMock())
    ptt.main([action])
    assert operation.call_count == 1


def test_sigterm() -> None:
    """SIGTERM を後始末が実行される例外へ変換する。"""
    with pytest.raises(KeyboardInterrupt):
        ptt.stop(15, None)


def test_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """単一ファイルとして起動できる。"""
    monkeypatch.setattr(sys, "argv", ["ptt_hid.py", "setup"])
    monkeypatch.setattr(signal, "signal", MagicMock())
    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=KeyboardInterrupt()))
    runpy.run_path("ptt_hid.py", run_name="__main__")


def test_udc_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """コントローラ未準備と複数台の誤選択を避ける。"""
    monkeypatch.setattr(ptt, "UDCS", tmp_path)
    with pytest.raises(RuntimeError):
        ptt.select_udc("")
    with pytest.raises(RuntimeError):
        ptt.select_udc("missing")
    (tmp_path / "test-udc.0").mkdir()
    assert ptt.select_udc("") == "test-udc.0"
    assert ptt.select_udc("test-udc.0") == "test-udc.0"
    (tmp_path / "test-udc.1").mkdir()
    with pytest.raises(RuntimeError):
        ptt.select_udc("")


def test_config_and_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GPIO と HID の設定を読み、明示した CLI 引数を優先する。"""
    configuration = tmp_path / "config.toml"
    configuration.write_text(
        '[gpio]\nchip="/dev/gpiochip1"\nline=18\n[hid]\ndevice="/dev/hidg1"\nudc="test"\n'
    )
    runner, creator = MagicMock(), MagicMock()
    monkeypatch.setattr(ptt, "run", runner)
    monkeypatch.setattr(ptt, "setup", creator)
    monkeypatch.setattr(signal, "signal", MagicMock())
    prefix = ["--config", str(configuration)]
    ptt.main([*prefix, "run"])
    runner.assert_called_with("/dev/gpiochip1", 18, "/dev/hidg1")
    ptt.main([*prefix, "setup"])
    creator.assert_called_with("test")
    ptt.main(["run", "--chip", "/dev/gpiochip2", "--line", "19", "--device", "/dev/hidg2"])
    runner.assert_called_with("/dev/gpiochip2", 19, "/dev/hidg2")
    ptt.main(["setup", "--udc", "explicit"])
    creator.assert_called_with("explicit")
