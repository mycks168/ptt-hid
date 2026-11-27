# ptt-hid

Turn a GPIO switch into the F13 key on a USB HID keyboard.
This standalone project creates a HID gadget on a USB controller and writes press and release reports to `/dev/hidgX`.
It does not provide networking, remote USB export, or remote connection management.

## Requirements

Linux, Python 3.11 or later, libgpiod v2, `libcomposite`, `usb_f_hid`, and an available USB Device Controller (UDC) are required.
The UDC can be a physical controller or a virtual controller provided by another component.
This project does not create controllers or start network transport services.

## Configuration

```bash
cp config.example.toml config.local.toml
```

| Setting | Purpose |
|---|---|
| `gpio.chip` | GPIO chip device path |
| `gpio.line` | GPIO line number |
| `hid.device` | Device path of the created HID gadget |
| `hid.udc` | Existing UDC name; leave empty to select automatically when exactly one UDC exists |

List controllers with `ls /sys/class/udc`. Select one explicitly if multiple controllers are available.
The example uses a switch between GPIO17 (BCM numbering, physical pin 11 on Raspberry Pi boards) and GND. Adjust it for your wiring.
If other HID gadgets exist, check which `/dev/hidgX` belongs to this gadget.
Keep deployment settings out of Git and distribution archives.

## Installation

Place the project files and `config.local.toml` on the device, then run these commands as a regular user:

```bash
sudo apt install python3-gpiod
sudo python3 ./install.py --config ./config.local.toml
sudo reboot
```

Code is installed in `/opt/ptt-hid`, configuration in `/etc/ptt-hid/config.toml`, and the service is named `ptt-hid.service`.
`--config` is required for the first installation. Reinstalling preserves the existing configuration.
The installer does not manage other services. Stop any program using the same GPIO line or UDC beforehand.
At startup, the service creates the HID gadget and begins monitoring GPIO. If the UDC is not ready yet, it retries after three seconds.
There is no shared code or dependency on the service names of external transport programs.

## Manual verification

Stop the installed service before running these commands manually:

```bash
sudo python3 ./ptt_hid.py --config ./config.local.toml setup
ls -l /dev/hidg*
sudo python3 ./ptt_hid.py --config ./config.local.toml run
```

When attached to a host as a USB HID device, it appears as `PTT F13 Keyboard` (`1209:0001`).
This USB ID is the default identity of the generated device, not a deployment-specific device identifier.
Use a standard input tool on the host to verify events:

```bash
sudo evtest
```

A press produces `KEY_F13 value 1`, a release produces `value 0`, and two presses produce `1 → 0 → 1 → 0`.
GPIO is sampled every five milliseconds, and a state is accepted after it remains stable for 20 milliseconds. No additional release delay is applied.
A press report contains eight bytes with HID Usage `0x68`; a release report contains eight zero bytes. The current state is also sent every 250 milliseconds.

On normal shutdown, the program attempts to send a release report. It continues monitoring GPIO while the host is disconnected or a transfer is pending.
Key release is not guaranteed after a connection failure or forced termination. Check the input state on the host and disconnect the device if necessary.

## Logs

```bash
systemctl status ptt-hid --no-pager
sudo journalctl -u ptt-hid -n 40 --no-pager
```

## Development

```bash
uv sync
uv run pytest
uv run ruff check *.py tests
uv run mypy *.py tests
uv run vulture *.py tests --min-confidence 60
uv run deptry .
```

Tests use substitutes for GPIO, USB controllers, and ConfigFS. USB enumeration, wiring, F13 events, and two-press behavior require separate hardware testing.
