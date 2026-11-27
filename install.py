"""GPIO から USB HID を生成するサービスを登録する。"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
UNIT = """[Unit]
Description=GPIO USB HID keyboard
StartLimitIntervalSec=0

[Service]
Type=exec
Environment=PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
WorkingDirectory=/opt/ptt-hid
ExecStartPre=/usr/bin/python3 /opt/ptt-hid/ptt_hid.py --config /etc/ptt-hid/config.toml setup
ExecStart=/usr/bin/python3 /opt/ptt-hid/ptt_hid.py --config /etc/ptt-hid/config.toml run
Restart=always
RestartSec=3
TimeoutStopSec=5

[Install]
WantedBy=multi-user.target
"""


def install(root: Path, configuration: Path | None) -> None:
    """実環境の設定を別管理し、再導入で上書きしない。"""
    target = root / "opt/ptt-hid"
    config = root / "etc/ptt-hid/config.toml"
    unit = root / "etc/systemd/system/ptt-hid.service"
    if not config.exists() and configuration is None:
        raise ValueError("初回導入には --config が必要です")
    for directory in (target, config.parent, unit.parent):
        directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE / "ptt_hid.py", target / "ptt_hid.py")
    if not config.exists():
        shutil.copyfile(str(configuration), config)
    unit.write_text(UNIT)


def main(argv: list[str] | None = None) -> None:
    """専用サービスのみを登録し、次回起動から開始する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        parser.error("sudo で実行してください")
    try:
        install(Path("/"), args.config)
    except (ValueError, FileNotFoundError) as error:
        parser.error(str(error))
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "ptt-hid.service"], check=True)
    print("サービスを登録しました。端末を再起動してください。")


if __name__ == "__main__":
    main()
