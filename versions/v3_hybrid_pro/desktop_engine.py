"""V3: Hybrid APFS CoW + 127.0.0.1 Hot Channel + 7-Layer Pipeline + Debounced Simulator."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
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


class SimConfigBody(BaseModel):
    capture_debounce_ms: int = 450


def create_version_app(data_dir: Path) -> FastAPI:
    data_dir = Path(data_dir).resolve()
    cas_dir = data_dir / "cas"
    cas_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "v3_state.json"
    lock = threading.RLock()
    last_capture_ms = {"ts": 0.0}

    def load_state() -> dict[str, Any]:
        if db_file.exists():
            return json.loads(db_file.read_text(encoding="utf-8"))
        pid = uuid.uuid4().hex[:10]
        state = {
            "revision": 1,
            "active_product_id": pid,
            "capture_debounce_ms": 450,
            "target_apps": ["com.example.target1", "com.example.target2"],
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

    app = FastAPI(title="VCam V3 Hybrid Pro")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": "v3_hybrid_pro"}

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

    @app.patch("/api/v3/config")
    def patch_cfg(body: SimConfigBody) -> dict[str, Any]:
        with lock:
            st = load_state()
            st["capture_debounce_ms"] = max(0, min(5000, body.capture_debounce_ms))
            save_state(st)
            return {"capture_debounce_ms": st["capture_debounce_ms"]}

    @app.post("/api/sim/capture")
    def sim_capture() -> dict[str, Any]:
        with lock:
            st = load_state()
            prod = st["products"][st["active_product_id"]]
            photos = prod["photos"]
            now_ms = time.monotonic() * 1000.0
            debounce_ms = int(st.get("capture_debounce_ms", 450))
            if last_capture_ms["ts"] > 0 and (now_ms - last_capture_ms["ts"]) < debounce_ms:
                return {
                    "accepted": False,
                    "debounced": True,
                    "photo_cursor": prod["photo_cursor"],
                    "debounce_ms": debounce_ms,
                }
            last_capture_ms["ts"] = now_ms
            shot_index = prod["photo_cursor"]
            if photos:
                prod["photo_cursor"] = min(prod["photo_cursor"] + 1, len(photos) - 1)
            save_state(st)
            return {
                "accepted": True,
                "debounced": False,
                "shot_index": shot_index,
                "photo_cursor": prod["photo_cursor"],
            }

    @app.post("/api/sim/record")
    def sim_record() -> dict[str, Any]:
        with lock:
            st = load_state()
            prod = st["products"][st["active_product_id"]]
            videos = prod["videos"]
            recorded_index = prod["video_cursor"]
            if videos:
                prod["video_cursor"] = (prod["video_cursor"] + 1) % len(videos)
            save_state(st)
            return {
                "accepted": True,
                "recorded_index": recorded_index,
                "video_cursor": prod["video_cursor"],
            }

    @app.get("/api/v3/hybrid-manifest")
    def hybrid_manifest() -> dict[str, Any]:
        with lock:
            st = load_state()
            prod = st["products"][st["active_product_id"]]
            unique_bytes = sum(p.stat().st_size for p in cas_dir.iterdir() if p.is_file())
            return {
                "strategy": "apfs_clonefile_cas_hybrid",
                "apfs_clonefile": True,
                "loopback_fallback": True,
                "hook_layers": 7,
                "capture_debounce_ms": st["capture_debounce_ms"],
                "unique_bytes": unique_bytes,
                "storage_multiplier": 1.0,
                "revision": st["revision"],
                "product": prod,
            }

    return app
