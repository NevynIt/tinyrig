"""Inventory and capture from configured physical Linux USB ports."""

import asyncio
import fcntl
import os
import stat
import struct
import termios
import time
import tty
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

SYSFS = Path("/sys/bus/usb/devices")
USBFS = Path("/dev/bus/usb")
HOTPLUG_SERIAL = Path("/dev/bench-serial")
TTY_CLASS = Path("/sys/class/tty")
CAPTURE_LIMIT = 32 * 1024


@dataclass(frozen=True)
class Port:
    path: str
    baud: int | None
    assert_dtr: bool = False
    ids: tuple[str, ...] = ()


def device_node(name: str, port: Port) -> Path:
    device = SYSFS / port.path
    try:
        vendor, product, bus, address, number = (
            (device / field).read_text().strip()
            for field in ("idVendor", "idProduct", "busnum", "devnum", "dev")
        )
        if port.ids != ("*",) and f"{vendor}:{product}" not in port.ids:
            raise ValueError(f"USB port {name} has unexpected device {vendor}:{product}")
        node = USBFS / f"{int(bus):03d}" / f"{int(address):03d}"
        info = node.stat(follow_symlinks=False)
        if not stat.S_ISCHR(info.st_mode) or info.st_rdev != os.makedev(*map(int, number.split(":"))):
            raise ValueError(f"USB device node for {name} does not match port {port.path}")
    except FileNotFoundError:
        raise ValueError(f"USB port {name} has no available device at {port.path}") from None
    return node


def serial_device_nodes(port: Port) -> list[Path]:
    nodes = []
    for name in inventory(port)["tty"]:
        node = Path("/dev") / name
        number = (TTY_CLASS / name / "dev").read_text().strip()
        info = node.stat(follow_symlinks=False)
        if not stat.S_ISCHR(info.st_mode) or info.st_rdev != os.makedev(*map(int, number.split(":"))):
            raise ValueError(f"Serial device node {name} does not match port {port.path}")
        nodes.append(node)
    return nodes


def inventory(port: Port) -> dict:
    device = SYSFS / port.path
    try:
        vendor = (device / "idVendor").read_text().strip()
        product = (device / "idProduct").read_text().strip()
    except FileNotFoundError:
        return {"usb_path": port.path, "vid_pid": None, "tty": []}
    root = device.resolve()
    interfaces = sorted(entry.name for entry in TTY_CLASS.glob("tty*")
                        if (entry / "device").resolve().is_relative_to(root))
    serial = device / "serial"
    return {"usb_path": port.path, "vid_pid": f"{vendor}:{product}",
            "serial": serial.read_text().strip() if serial.exists() else None, "tty": interfaces}


def open_port(port: Port):
    interfaces = inventory(port)["tty"]
    if len(interfaces) != 1:
        return None
    name = interfaces[0]
    major, minor = map(int, (TTY_CLASS / name / "dev").read_text().strip().split(":"))
    directory = HOTPLUG_SERIAL if HOTPLUG_SERIAL.is_dir() else Path("/dev")
    fd = os.open(directory / name, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_rdev != os.makedev(major, minor) or inventory(port)["tty"] != [name]:
            raise OSError("USB serial endpoint changed while opening")
        previous = termios.tcgetattr(fd)
        tty.setraw(fd, termios.TCSANOW)
        settings = termios.tcgetattr(fd)
        settings[2] |= termios.CLOCAL | termios.CREAD
        settings[4] = settings[5] = getattr(termios, f"B{port.baud}")
        termios.tcsetattr(fd, termios.TCSANOW, settings)
        if port.assert_dtr:
            fcntl.ioctl(fd, termios.TIOCMBIS, struct.pack("i", termios.TIOCM_DTR))
        return fd, name, previous
    except (OSError, ValueError, termios.error):
        os.close(fd)
        raise


def close_port(connection):
    fd, _, previous = connection
    with suppress(OSError, termios.error):
        termios.tcsetattr(fd, termios.TCSANOW, previous)
    os.close(fd)


async def capture(port: Port, seconds: int, finished: asyncio.Event | None = None) -> dict:
    deadline = time.monotonic() + seconds
    after_command = False
    connection = None
    last_error = None
    events = []
    size = 0
    truncated = False

    def record(event, **details):
        nonlocal truncated
        if len(events) < 512:
            events.append({"at": time.time(), "event": event, **details})
        else:
            truncated = True

    try:
        while time.monotonic() < deadline:
            if finished is not None and finished.is_set() and not after_command:
                deadline = min(deadline, time.monotonic() + 2)
                after_command = True
            if connection is None:
                try:
                    connection = open_port(port)
                except (OSError, ValueError, termios.error) as error:
                    if str(error) != last_error:
                        last_error = str(error)
                        record("open_error", error=last_error)
                if connection is not None:
                    last_error = None
                    record("connected", tty=connection[1], dtr_asserted=port.assert_dtr or None)
            if connection is not None:
                try:
                    data = os.read(connection[0], 4096)
                except BlockingIOError:
                    data = None
                except OSError:
                    data = b""
                if data == b"":
                    record("disconnected", tty=connection[1])
                    close_port(connection)
                    connection = None
                elif data:
                    kept = data[:CAPTURE_LIMIT - size]
                    if kept:
                        record("data", text=kept.decode("utf-8", errors="replace"))
                    size += len(kept)
                    truncated |= len(kept) != len(data)
            await asyncio.sleep(0.05)
    finally:
        if connection is not None:
            close_port(connection)
    return {"usb_path": port.path, "events": events, "truncated": truncated}
