"""V4: Apple usbmuxd USB Tunnel + Wi-Fi Dual-Mode Failover desktop engine."""

from __future__ import annotations

import hashlib
import json
import plistlib
import socket
import struct
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from pydantic import BaseModel

USBMUXD_VERSION = 1
USBMUXD_MSG_PLIST = 8


def pack_usbmux_packet(tag: int, payload: dict[str, Any]) -> bytes:
    plist_bytes = plistlib.dumps(payload, fmt=plistlib.FMT_XML)
    length = 16 + len(plist_bytes)
    header = struct.pack("<IIII", length, USBMUXD_VERSION, USBMUXD_MSG_PLIST, tag)
    return header + plist_bytes


def recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("usbmuxd connection closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_usbmux_packet(sock: socket.socket) -> tuple[int, dict[str, Any]]:
    header = recv_exact(sock, 16)
    length, _ver, _msg, tag = struct.unpack("<IIII", header)
    body = recv_exact(sock, max(0, length - 16))
    return tag, plistlib.loads(body)


def probe_usbmuxd_devices(
    host: str = "127.0.0.1", port: int = 27015, timeout: float = 0.8
) -> dict[str, Any]:
    """Query Apple usbmuxd for connected USB iOS devices; fails over cleanly if offline."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(
                pack_usbmux_packet(
                    1,
                    {
                        "MessageType": "ListDevices",
                        "ClientVersionString": "VCamSyncV4",
                        "ProgName": "VCamSync",
                    },
                )
            )
            _tag, resp = read_usbmux_packet(sock)
            raw_list = resp.get("DeviceList", [])
            devices = []
            for entry in raw_list:
                props = entry.get("Properties", {})
                if props.get("ConnectionType") == "USB":
                    devices.append(
                        {
                            "device_id": entry.get("DeviceID"),
                            "serial": props.get("SerialNumber", ""),
                            "product_id": props.get("ProductID", 0),
                        }
                    )
            return {
                "usb_available": True,
                "devices": devices,
                "transport_mode": "usb_tunnel" if devices else "wifi_failover",
                "error": "",
            }
    except OSError as exc:
        return {
            "usb_available": False,
            "devices": [],
            "transport_mode": "wifi_failover",
            "error": str(exc),
        }


class ProductCreate(BaseModel):
    name: str
    note: str = ""


class ReorderBody(BaseModel):
    kind: str = "photo"
    ordered_ids: list[str]


class StepBody(BaseModel):
    kind: str = "photo"
    delta: int = 1
    reset: bool = False


def create_version_app(data_dir: Path) -> FastAPI:
    data_dir = Path(data_dir).resolve()
    media_dir = data_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "v4_state.json"
    lock = threading.RLock()

    def load_state() -> dict[str, Any]:
        if db_file.exists():
            return json.loads(db_file.read_text(encoding="utf-8"))
        pid = uuid.uuid4().hex[:10]
        state = {
            "revision": 1,
            "active_product_id": pid,
            "products": {
                pid: {
                    "id": pid,
                    "name": "默认商品包",
                    "note": "",
                    "photo_cursor": 0,
                    "video_cursor": 0,
                    "photos": [],
                    "videos": [],
                }
            },
        }
        db_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return state

    def save_state(state: dict[str, Any]) -> None:
        db_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    meta_path = Path(__file__).resolve().parent / "version_meta.json"
    version_meta = json.loads(meta_path.read_text(encoding="utf-8"))

    app = FastAPI(title="VCam V4 USB Tunnel")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": "v4_usb_tunnel"}

    @app.get("/api/version/meta")
    def get_meta() -> dict[str, Any]:
        return version_meta

    @app.get("/api/v4/usb/devices")
    def list_usb_devices(
        host: str = Query(default="127.0.0.1"),
        port: int = Query(default=27015),
    ) -> dict[str, Any]:
        return probe_usbmuxd_devices(host=host, port=port)

    @app.post("/api/products")
    def create_product(body: ProductCreate) -> dict[str, Any]:
        with lock:
            st = load_state()
            pid = uuid.uuid4().hex[:10]
            st["products"][pid] = {
                "id": pid,
                "name": body.name,
                "note": body.note,
                "photo_cursor": 0,
                "video_cursor": 0,
                "photos": [],
                "videos": [],
            }
            st["active_product_id"] = pid
            st["revision"] += 1
            save_state(st)
            return {"product": st["products"][pid], "revision": st["revision"]}

    @app.post("/api/products/{pid}/media")
    async def upload_media(pid: str, files: list[UploadFile] = File(...)) -> dict[str, Any]:
        with lock:
            st = load_state()
            prod = st["products"].get(pid)
            if prod is None:
                raise HTTPException(status_code=404, detail="Product not found")
            added = []
            for uf in files:
                raw = await uf.read()
                name = uf.filename or "file.bin"
                ext = Path(name).suffix.lower() or ".jpg"
                kind = "video" if ext in {".mp4", ".mov", ".m4v"} else "photo"
                sha = hashlib.sha256(raw).hexdigest()
                fn = f"{sha}{ext}"
                (media_dir / fn).write_bytes(raw)
                item = {
                    "id": uuid.uuid4().hex[:10],
                    "kind": kind,
                    "filename": fn,
                    "original_name": name,
                    "sha256": sha,
                    "size": len(raw),
                    "created_at": time.time(),
                }
                prod["photos" if kind == "photo" else "videos"].append(item)
                added.append(item)
            st["revision"] += 1
            save_state(st)
            return {"added": added, "revision": st["revision"]}

    @app.post("/api/products/{pid}/reorder")
    def reorder(pid: str, body: ReorderBody) -> dict[str, Any]:
        with lock:
            st = load_state()
            prod = st["products"].get(pid)
            if prod is None:
                raise HTTPException(status_code=404, detail="Product not found")
            key = "photos" if body.kind == "photo" else "videos"
            by_id = {x["id"]: x for x in prod[key]}
            new_list = [by_id[i] for i in body.ordered_ids if i in by_id]
            seen = {x["id"] for x in new_list}
            new_list.extend(x for x in prod[key] if x["id"] not in seen)
            prod[key] = new_list
            st["revision"] += 1
            save_state(st)
            return {"items": new_list, "revision": st["revision"]}

    @app.post("/api/queue/step")
    def step_cursor(body: StepBody) -> dict[str, Any]:
        with lock:
            st = load_state()
            prod = st["products"][st["active_product_id"]]
            key = "photos" if body.kind == "photo" else "videos"
            ckey = "photo_cursor" if body.kind == "photo" else "video_cursor"
            items = prod[key]
            if not items or body.reset:
                prod[ckey] = 0
            else:
                prod[ckey] = max(0, min(prod[ckey] + body.delta, len(items) - 1))
            save_state(st)
            return {"photo_cursor": prod["photo_cursor"], "video_cursor": prod["video_cursor"]}

    return app
