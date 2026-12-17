"""V2: Content-Addressed Storage (CAS) + 127.0.0.1 Loopback Live Frame Streaming engine."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel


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
    cas_dir = data_dir / "cas"
    cas_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "v2_state.json"
    lock = threading.RLock()

    def load_state() -> dict[str, Any]:
        if db_file.exists():
            return json.loads(db_file.read_text(encoding="utf-8"))
        pid = uuid.uuid4().hex[:10]
        state = {
            "revision": 1,
            "active_product_id": pid,
            "enabled": True,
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

    app = FastAPI(title="VCam V2 Loopback Streaming")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": "v2_loopback_streaming"}

    @app.get("/api/version/meta")
    def get_meta() -> dict[str, Any]:
        return version_meta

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
            dedup_hits = 0
            for uf in files:
                raw = await uf.read()
                name = uf.filename or "file.bin"
                ext = Path(name).suffix.lower() or ".jpg"
                kind = "video" if ext in {".mp4", ".mov", ".m4v"} else "photo"
                sha = hashlib.sha256(raw).hexdigest()
                cas_name = f"{sha}{ext}"
                cas_path = cas_dir / cas_name
                if cas_path.exists():
                    dedup_hits += 1
                else:
                    cas_path.write_bytes(raw)
                item = {
                    "id": uuid.uuid4().hex[:10],
                    "kind": kind,
                    "cas_key": cas_name,
                    "original_name": name,
                    "sha256": sha,
                    "size": len(raw),
                    "created_at": time.time(),
                }
                prod["photos" if kind == "photo" else "videos"].append(item)
                added.append(item)
            st["revision"] += 1
            save_state(st)
            return {
                "added": added,
                "deduplicated_count": dedup_hits,
                "cas_object_count": len(list(cas_dir.iterdir())),
                "revision": st["revision"],
            }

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

    @app.post("/api/v2/hotkey/{action}")
    def hotkey(action: str) -> dict[str, Any]:
        with lock:
            st = load_state()
            prod = st["products"][st["active_product_id"]]
            photos = prod["photos"]
            if action == "next" and photos:
                prod["photo_cursor"] = min(prod["photo_cursor"] + 1, len(photos) - 1)
            elif action == "prev" and photos:
                prod["photo_cursor"] = max(0, prod["photo_cursor"] - 1)
            elif action == "reset":
                prod["photo_cursor"] = 0
            elif action == "toggle":
                st["enabled"] = not st["enabled"]
            save_state(st)
            return {"enabled": st["enabled"], "photo_cursor": prod["photo_cursor"]}

    @app.get("/api/v2/frame/current.jpg")
    def current_frame() -> Response:
        with lock:
            st = load_state()
            prod = st["products"][st["active_product_id"]]
            photos = prod["photos"]
            if not photos:
                raise HTTPException(status_code=404, detail="No photo queued")
            idx = max(0, min(prod["photo_cursor"], len(photos) - 1))
            cas_path = cas_dir / photos[idx]["cas_key"]
            return Response(content=cas_path.read_bytes(), media_type="image/jpeg")

    @app.get("/api/v2/stream.mjpeg")
    def mjpeg_stream(max_frames: int = Query(default=3, ge=1, le=30)) -> StreamingResponse:
        def gen():
            for _ in range(max_frames):
                with lock:
                    st = load_state()
                    prod = st["products"][st["active_product_id"]]
                    photos = prod["photos"]
                    if not photos:
                        break
                    idx = max(0, min(prod["photo_cursor"], len(photos) - 1))
                    frame_bytes = (cas_dir / photos[idx]["cas_key"]).read_bytes()
                yield (
                    b"--vcamframe\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(frame_bytes)}\r\n\r\n".encode("ascii")
                    + frame_bytes
                    + b"\r\n"
                )

        return StreamingResponse(
            gen(), media_type="multipart/x-mixed-replace; boundary=vcamframe"
        )

    @app.get("/api/v2/storage-stats")
    def storage_stats() -> dict[str, Any]:
        unique_bytes = sum(p.stat().st_size for p in cas_dir.iterdir() if p.is_file())
        return {
            "strategy": "cas_dedup_loopback",
            "unique_bytes": unique_bytes,
            "storage_multiplier": 1.0,
        }

    return app
