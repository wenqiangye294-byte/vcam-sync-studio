"""Apple usbmuxd v1 binary-plist client and TCP tunnel manager for VCam Sync Studio."""

from __future__ import annotations

import logging
import os
import plistlib
import select
import socket
import struct
import threading
from typing import Any

logger = logging.getLogger("vcam_desktop.usb_tunnel")

USBMUXD_VERSION = 1
USBMUXD_MSG_PLIST = 8


def pack_usbmux_packet(tag: int, payload: dict[str, Any]) -> bytes:
    """Serialize a usbmuxd v1 binary-header + XML-plist packet."""
    body = plistlib.dumps(payload, fmt=plistlib.FMT_XML)
    length = 16 + len(body)
    header = struct.pack("<IIII", length, USBMUXD_VERSION, USBMUXD_MSG_PLIST, tag)
    return header + body


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("usbmuxd closed connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_usbmux_packet(sock: socket.socket) -> tuple[int, dict[str, Any]]:
    """Read and parse a single usbmuxd v1 plist response packet."""
    header = _recv_exact(sock, 16)
    length, _ver, _msg, tag = struct.unpack("<IIII", header)
    body = _recv_exact(sock, max(0, length - 16))
    return tag, plistlib.loads(body)


def _open_usbmux_socket(
    host: str = "127.0.0.1", port: int = 27015, timeout: float = 1.0
) -> socket.socket:
    unix_sock = "/var/run/usbmuxd"
    if os.name != "nt" and hasattr(socket, "AF_UNIX") and os.path.exists(unix_sock):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(unix_sock)
        return s
    s = socket.create_connection((host, port), timeout=timeout)
    s.settimeout(timeout)
    return s


def list_usb_devices(
    host: str = "127.0.0.1", port: int = 27015, timeout: float = 0.8
) -> dict[str, Any]:
    """Enumerate iOS devices connected over USB via Apple usbmuxd."""
    try:
        with _open_usbmux_socket(host=host, port=port, timeout=timeout) as sock:
            sock.sendall(
                pack_usbmux_packet(
                    1,
                    {
                        "MessageType": "ListDevices",
                        "ClientVersionString": "VCamSyncStudio",
                        "ProgName": "VCamSync",
                    },
                )
            )
            _tag, resp = read_usbmux_packet(sock)
            devices: list[dict[str, Any]] = []
            for entry in resp.get("DeviceList", []):
                props = entry.get("Properties", {})
                if props.get("ConnectionType") == "USB":
                    devices.append(
                        {
                            "device_id": int(entry.get("DeviceID", 0)),
                            "serial": str(props.get("SerialNumber", "")),
                            "product_id": int(props.get("ProductID", 0)),
                        }
                    )
            return {
                "usbmuxd_reachable": True,
                "devices": devices,
                "error": "",
            }
    except OSError as exc:
        return {
            "usbmuxd_reachable": False,
            "devices": [],
            "error": str(exc),
        }


def _relay_pair(a: socket.socket, b: socket.socket, stop_ev: threading.Event) -> None:
    try:
        a.setblocking(False)
        b.setblocking(False)
        while not stop_ev.is_set():
            readable, _, _ = select.select([a, b], [], [], 0.3)
            for s in readable:
                other = b if s is a else a
                data = s.recv(65536)
                if not data:
                    return
                other.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.close()
            except OSError:
                pass


class USBTunnelManager:
    """Manages an optional local TCP -> iPhone USB tunnel via usbmuxd Connect."""

    def __init__(self, usbmux_host: str = "127.0.0.1", usbmux_port: int = 27015) -> None:
        self.usbmux_host = usbmux_host
        self.usbmux_port = usbmux_port
        self._lock = threading.RLock()
        self._stop_ev = threading.Event()
        self._listen_sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self.active = False
        self.local_port: int | None = None
        self.remote_port: int | None = None
        self.device_id: int | None = None
        self.last_error: str = ""
        self._last_reachable: bool = False
        self._last_devices: list[dict[str, Any]] = []

    def cached_status(self) -> dict[str, Any]:
        """Return instantaneous cached USB status without blocking the event loop."""
        with self._lock:
            return {
                "usbmuxd_reachable": self._last_reachable,
                "usb_devices": list(self._last_devices),
                "tunnel_active": self.active,
                "local_port": self.local_port,
                "remote_port": self.remote_port,
                "device_id": self.device_id,
                "error": self.last_error,
            }

    def status(self) -> dict[str, Any]:
        probe = list_usb_devices(
            host=self.usbmux_host, port=self.usbmux_port, timeout=0.25
        )
        with self._lock:
            self._last_reachable = probe["usbmuxd_reachable"]
            self._last_devices = list(probe["devices"])
            return {
                "usbmuxd_reachable": probe["usbmuxd_reachable"],
                "usb_devices": probe["devices"],
                "tunnel_active": self.active,
                "local_port": self.local_port,
                "remote_port": self.remote_port,
                "device_id": self.device_id,
                "error": self.last_error or probe["error"],
            }

    def start_tunnel(
        self,
        *,
        local_port: int = 18761,
        remote_port: int = 18765,
        device_id: int | None = None,
    ) -> dict[str, Any]:
        self.stop_tunnel()
        probe = list_usb_devices(host=self.usbmux_host, port=self.usbmux_port)
        if not probe["usbmuxd_reachable"]:
            with self._lock:
                self.last_error = "未检测到 Apple Mobile Device Support (usbmuxd 27015)"
            return self.status()
        if not probe["devices"]:
            with self._lock:
                self.last_error = "未检测到通过 USB 数据线连接的 iPhone"
            return self.status()

        chosen_id = device_id or probe["devices"][0]["device_id"]
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", local_port))
            sock.listen(8)
            sock.settimeout(0.4)
        except OSError as exc:
            sock.close()
            with self._lock:
                self.last_error = f"绑定本地隧道端口失败: {exc}"
            return self.status()

        with self._lock:
            self._stop_ev.clear()
            self._listen_sock = sock
            self.active = True
            self.local_port = sock.getsockname()[1]
            self.remote_port = remote_port
            self.device_id = chosen_id
            self.last_error = ""
            self._thread = threading.Thread(
                target=self._accept_loop,
                args=(chosen_id, remote_port),
                name="VCamUSBTunnel",
                daemon=True,
            )
            self._thread.start()
        return self.status()

    def stop_tunnel(self) -> dict[str, Any]:
        with self._lock:
            self._stop_ev.set()
            self.active = False
            if self._listen_sock is not None:
                try:
                    self._listen_sock.close()
                except OSError:
                    pass
                self._listen_sock = None
            th = self._thread
            self._thread = None
        if th and th.is_alive():
            th.join(timeout=1.5)
        return self.status()

    def _accept_loop(self, device_id: int, remote_port: int) -> None:
        while not self._stop_ev.is_set() and self._listen_sock is not None:
            try:
                cli, _ = self._listen_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                mux = _open_usbmux_socket(
                    host=self.usbmux_host, port=self.usbmux_port, timeout=2.0
                )
                mux.sendall(
                    pack_usbmux_packet(
                        2,
                        {
                            "MessageType": "Connect",
                            "ClientVersionString": "VCamSyncStudio",
                            "ProgName": "VCamSync",
                            "DeviceID": device_id,
                            "PortNumber": socket.htons(remote_port),
                        },
                    )
                )
                _tag, resp = read_usbmux_packet(mux)
                if resp.get("Number", 1) != 0:
                    mux.close()
                    cli.close()
                    continue
                threading.Thread(
                    target=_relay_pair,
                    args=(cli, mux, self._stop_ev),
                    daemon=True,
                ).start()
            except OSError:
                try:
                    cli.close()
                except OSError:
                    pass
