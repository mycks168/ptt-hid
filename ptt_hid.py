"""GPIO スイッチを F13 の USB HID キーボードにする。"""

from __future__ import annotations

import argparse
import errno
import logging
import os
import signal
import subprocess
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

LOG = logging.getLogger("ptt-hid")
CONFIGFS = Path("/sys/kernel/config")
GADGET_NAME = "ptt_hid"
UDCS = Path("/sys/class/udc")
POLL_SECONDS = 0.005
DEBOUNCE_SECONDS = 0.020
REFRESH_SECONDS = 0.250
# F13 の Usage 0x68 を範囲に含める。標準ブート用の最大値 0x65 では不足する。
REPORT_DESCRIPTOR = bytes.fromhex(
    "05010906a101050719e029e71500250175019508810295017508810195067508150026e7000507190029e78100c0"
)
RELEASE_REPORT = bytes(8)
PRESS_REPORT = bytes([0, 0, 0x68, 0, 0, 0, 0, 0])


@dataclass
class Debouncer:
    """短いチャタリングだけを除き、2 回押しの解放を維持する。"""

    candidate: bool = False
    stable: bool = False
    since: float = 0.0

    def update(self, raw: bool, now: float) -> bool:
        """20ms 同じ値が続いた状態を返す。"""
        if raw != self.candidate:
            self.candidate = raw
            self.since = now
        if now - self.since >= DEBOUNCE_SECONDS:
            self.stable = self.candidate
        return self.stable


def create_gadget(base: Path, udc: str) -> None:
    """ConfigFS に HID を定義し、仮想 USB コントローラへ割り当てる。"""
    gadget = base / "usb_gadget" / GADGET_NAME
    function = gadget / "functions/hid.ptt"
    if gadget.exists():
        if (gadget / "UDC").read_text().strip() != udc:
            raise RuntimeError("PTT gadget が未完成か別の UDC を使用しています")
        if (function / "report_desc").read_bytes() != REPORT_DESCRIPTOR:
            raise RuntimeError("既存 PTT gadget の HID 記述子が異なります")
        LOG.info("PTT HID はすでに設定されています")
        return
    gadget.mkdir()
    strings = gadget / "strings/0x409"
    config = gadget / "configs/c.1"
    for directory in (strings, function, config / "strings/0x409"):
        directory.mkdir(parents=True, exist_ok=True)
    attributes = {
        "idVendor": "0x1209",
        "idProduct": "0x0001",
        "bcdDevice": "0x0100",
        "bcdUSB": "0x0200",
        "strings/0x409/serialnumber": "ptt-hid-01",
        "strings/0x409/manufacturer": "ptt-hid",
        "strings/0x409/product": "PTT F13 Keyboard",
        "configs/c.1/strings/0x409/configuration": "PTT HID",
        "configs/c.1/MaxPower": "2",
        "functions/hid.ptt/protocol": "1",
        "functions/hid.ptt/subclass": "0",
        "functions/hid.ptt/report_length": "8",
    }
    for name, value in attributes.items():
        (gadget / name).write_text(value + "\n")
    (function / "report_desc").write_bytes(REPORT_DESCRIPTOR)
    (config / "hid.ptt").symlink_to(function)
    (gadget / "UDC").write_text(udc + "\n")
    LOG.info("PTT HID を %s に作成しました", udc)


def select_udc(requested: str) -> str:
    """物理・仮想を区別せず利用者が準備した USB コントローラを使う。"""
    if requested:
        if not (UDCS / requested).is_dir():
            raise RuntimeError("指定した UDC が存在しません")
        return requested
    available = sorted(UDCS.iterdir())
    if len(available) != 1:
        raise RuntimeError("UDC が存在しないか複数あります。使用する UDC を指定してください")
    return available[0].name


def setup(udc: str = "") -> None:
    """既存の USB コントローラに HID を割り当てる。"""
    for module in ("libcomposite", "usb_f_hid"):
        subprocess.run(["modprobe", module], check=True)
    if not os.path.ismount(CONFIGFS):
        subprocess.run(["mount", "-t", "configfs", "none", str(CONFIGFS)], check=True)
    create_gadget(CONFIGFS, select_udc(udc))


def write_report(fd: int, pressed: bool) -> bool:
    """ホスト未接続や転送待ちで GPIO の監視を止めない。"""
    report = PRESS_REPORT if pressed else RELEASE_REPORT
    try:
        size = os.write(fd, report)
    except OSError as error:
        if error.errno in (errno.EAGAIN, errno.ESHUTDOWN, errno.ENODEV, errno.EPIPE):
            return False
        raise
    if size != len(report):
        raise RuntimeError("HID レポートの書き込みが途中で終了しました")
    return True


@dataclass
class ReportWriter:
    """送信できた状態と時刻だけを保持し、未接続時に再試行する。"""

    fd: int
    previous: bool | None = None
    sent_at: float = 0.0

    def emit(self, state: bool, now: float) -> None:
        """状態変化と定期同期で同じ HID レポートを使う。"""
        if (state != self.previous or now - self.sent_at >= REFRESH_SECONDS) and write_report(self.fd, state):
            if state != self.previous:
                LOG.info("F13 %s", "押下" if state else "解放")
            self.previous = state
            self.sent_at = now


def forward(fd: int, pressed: Callable[[], bool]) -> None:
    """変化時と再接続への状態同期用に HID レポートを書く。"""
    debouncer = Debouncer(since=time.monotonic())
    writer = ReportWriter(fd)
    try:
        while True:
            now = time.monotonic()
            state = debouncer.update(pressed(), now)
            writer.emit(state, now)
            time.sleep(POLL_SECONDS)
    finally:
        if not write_report(fd, False):
            LOG.warning("解放レポートを送れませんでした。ホストで入力デバイスの接続状態を確認してください")


def run(chip: str, line: int, device: str) -> None:
    """GPIO を読み、端末上の HID gadget デバイスへ書く。"""
    import gpiod
    from gpiod.line import Bias, Direction, Value

    settings = gpiod.LineSettings(direction=Direction.INPUT, bias=Bias.PULL_UP, active_low=True)
    with gpiod.request_lines(chip, consumer="ptt-hid", config={line: settings}) as request:
        fd = os.open(device, os.O_WRONLY | os.O_NONBLOCK)
        try:
            LOG.info("GPIO %s ライン %d → %s（F13）", chip, line, device)
            forward(fd, lambda: request.get_value(line) == Value.ACTIVE)
        finally:
            os.close(fd)


def stop(_signum: int, _frame: FrameType | None) -> None:
    """通常のプロセス停止時も解放レポートを試みる。"""
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> None:
    """端末上でセットアップと GPIO 監視を行う。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="GPIO と HID の設定ファイル")
    actions = parser.add_subparsers(dest="action", required=True)
    creator = actions.add_parser("setup", help="USB HID を作成する")
    creator.add_argument("--udc", default=None)
    runner = actions.add_parser("run", help="GPIO の状態を HID レポートへ変換する")
    runner.add_argument("--chip", default=None)
    runner.add_argument("--line", type=int, default=None)
    runner.add_argument("--device", default=None)
    args = parser.parse_args(argv)
    config = tomllib.loads(args.config.read_text()) if args.config else {}
    gpio = config.get("gpio", {})
    hid = config.get("hid", {})
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    signal.signal(signal.SIGTERM, stop)
    try:
        if args.action == "setup":
            setup(args.udc if args.udc is not None else hid.get("udc", ""))
        else:
            run(
                args.chip if args.chip is not None else gpio.get("chip", "/dev/gpiochip0"),
                args.line if args.line is not None else gpio.get("line", 17),
                args.device if args.device is not None else hid.get("device", "/dev/hidg0"),
            )
    except KeyboardInterrupt:
        LOG.info("PTT を停止しました")


if __name__ == "__main__":
    main()
