"""Device-filtered Linux USB packet capture for an assigned bench command."""

import asyncio
import ctypes
import json
import os
import secrets
import shutil
import struct
import tempfile
import threading
from pathlib import Path

from . import files, usb


TRACE_ENV = "TINYRIG_BENCH_TRACE_PORTS"
USB_LINUX_MMAPPED = 220
SNAPLEN = 262144
CAPTURE_LIMIT = 128 * 1024 * 1024


class PacketHeader(ctypes.Structure):
    _fields_ = [
        ("seconds", ctypes.c_long), ("microseconds", ctypes.c_long),
        ("captured", ctypes.c_uint), ("length", ctypes.c_uint),
    ]


class CaptureStats(ctypes.Structure):
    _fields_ = [("received", ctypes.c_uint), ("dropped", ctypes.c_uint), ("interface_dropped", ctypes.c_uint)]


def ports():
    return json.loads(os.environ.get(TRACE_ENV, "{}"))


def device_generation(name, physical):
    node = usb.device_node(name, usb.Port(physical, None, ids=("*",)))
    device = usb.SYSFS / physical
    return node, device.stat().st_ino, (device / "idVendor").read_text(), (device / "idProduct").read_text()


def libpcap():
    try:
        library = ctypes.CDLL("libpcap.so.0.8")
    except OSError:
        raise ValueError("Install libpcap in the factory image to trace USB") from None
    handle = ctypes.c_void_p
    string = ctypes.c_char_p
    integer = ctypes.c_int
    pointer = ctypes.POINTER
    signatures = {
        "pcap_open_live": (handle, [string, integer, integer, integer, string]),
        "pcap_setnonblock": (integer, [handle, integer, string]),
        "pcap_datalink": (integer, [handle]),
        "pcap_next_ex": (integer, [handle, pointer(pointer(PacketHeader)), pointer(ctypes.c_void_p)]),
        "pcap_stats": (integer, [handle, pointer(CaptureStats)]),
        "pcap_geterr": (string, [handle]),
        "pcap_close": (None, [handle]),
    }
    for name, (result, args) in signatures.items():
        function = getattr(library, name)
        function.restype = result
        function.argtypes = args
    return library


def record(library, handle, destination, stop, bus, address):
    destination.write(struct.pack("=IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, SNAPLEN, USB_LINUX_MMAPPED))
    header = ctypes.POINTER(PacketHeader)()
    payload = ctypes.c_void_p()
    count = truncated = 0
    while not stop.is_set():
        status = library.pcap_next_ex(handle, ctypes.byref(header), ctypes.byref(payload))
        if status == 0:
            stop.wait(0.01)
            continue
        if status < 0:
            raise ValueError(f"USB capture stopped: {library.pcap_geterr(handle).decode(errors='replace')}")
        packet = header.contents
        if packet.captured < 64:
            continue
        identity = ctypes.string_at(payload.value + 11, 3)
        if identity[0] != address or struct.unpack_from("=H", identity, 1)[0] != bus:
            continue
        if destination.tell() + 16 + packet.captured > CAPTURE_LIMIT:
            raise ValueError("USB trace exceeded the capture size limit")
        destination.write(struct.pack("=IIII", packet.seconds, packet.microseconds, packet.captured, packet.length))
        destination.write(ctypes.string_at(payload, packet.captured))
        count += 1
        truncated += packet.captured < packet.length
    stats = CaptureStats()
    if library.pcap_stats(handle, ctypes.byref(stats)) < 0:
        raise ValueError("USB capture could not read kernel drop statistics")
    return {"packets": count, "truncated": truncated, "dropped": stats.dropped,
            "interface_dropped": stats.interface_dropped}


async def around(state: Path, seat: str, port: str, work):
    configured = ports()
    if port not in configured:
        raise ValueError(f"USB tracing is unavailable for port {port!r}; configured ports: {', '.join(configured)}")
    physical = configured[port]
    generation = device_generation(port, physical)
    bus, address = map(int, generation[0].parts[-2:])
    if not Path(f"/dev/usbmon{bus}").is_char_device():
        raise ValueError(f"The factory does not have a binary USB monitor for bus {bus}")
    library = libpcap()
    error = ctypes.create_string_buffer(256)
    handle = library.pcap_open_live(f"usbmon{bus}".encode(), SNAPLEN, 0, 50, error)
    if not handle:
        raise ValueError(f"Could not open the USB monitor: {error.value.decode(errors='replace')}")
    try:
        if library.pcap_datalink(handle) != USB_LINUX_MMAPPED:
            raise ValueError("The USB monitor did not supply extended Linux USB headers")
        if library.pcap_setnonblock(handle, 1, error) < 0:
            raise ValueError(f"Could not configure the USB monitor: {error.value.decode(errors='replace')}")
        with tempfile.TemporaryFile(dir=state) as capture:
            stop = threading.Event()
            recording = asyncio.create_task(asyncio.to_thread(record, library, handle, capture, stop, bus, address))
            try:
                result = await work()
            finally:
                stop.set()
                try:
                    summary = await asyncio.shield(recording)
                except asyncio.CancelledError:
                    await recording
                    raise
            if generation != device_generation(port, physical):
                raise ValueError("USB device changed during capture; the trace was discarded")
            filename = f"usb-{secrets.token_hex(8)}.pcap"
            capture.seek(0)
            with files.directory_fd(state / "shared", (seat,)) as directory:
                fd = os.open(filename, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=directory)
                with os.fdopen(fd, "wb") as saved:
                    shutil.copyfileobj(capture, saved)
    finally:
        library.pcap_close(handle)
    return result | {"usb_trace": {
        "path": f"{seat}/{filename}", "port": port, "physical_path": physical,
        "bus": bus, "address": address, **summary,
    }}
