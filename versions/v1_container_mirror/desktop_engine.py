"""V1: Offline Container Copy Mirror desktop engine (baseline implementation)."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response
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


class MirrorTargetsBody(BaseModel):
    target_apps: list[str]


def create_version_app(data_dir: Path) -> FastAPI:
    data_dir = Path(data_dir).resolve()
    media_root = data_dir / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "v1_state.json"
    lock = threading.RLock()

    def load_state() -> dict[str, Any]:
        if db_file.exists():
            return json.loads(db_file.read_text(encoding="utf-8"))
        pid = uuid.uuid4().hex[:10]
        state = {
            "revision": 1,
            "active_product_id": pid,
            "target_apps": ["com.example.target1"],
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

    app = FastAPI(title="VCam V1 Container Mirror")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": "v1_container_mirror"}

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
            prod_dir = media_root / pid
            prod_dir.mkdir(parents=True, exist_ok=True)
            added = []
            for uf in files:
                raw = await uf.read()
                name = uf.filename or "file.bin"
                ext = Path(name).suffix.lower()
                kind = "video" if ext in {".mp4", ".mov", ".m4v"} else "photo"
                mid = uuid.uuid4().hex[:10]
                fn = f"{mid}{ext or '.jpg'}"
                # V1 performs full un-deduplicated file writes per product
                (prod_dir / fn).write_bytes(raw)
                item = {
                    "id": mid,
                    "kind": kind,
                    "filename": fn,
                    "original_name": name,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "size": len(raw),
                    "created_at": time.time(),
                }
                prod["photos" if kind == "photo" else "videos"].append(item)
                added.append(item)
            st["revision"] += 1
            save_state(st)
            return {"added": added, "deduplicated_count": 0, "revision": st["revision"]}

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

    @app.post("/api/v1/targets")
    def set_targets(body: MirrorTargetsBody) -> dict[str, Any]:
        with lock:
            st = load_state()
            st["target_apps"] = list(body.target_apps)
            save_state(st)
            return {"target_apps": st["target_apps"]}

    @app.get("/api/v1/mirror-manifest")
    def mirror_manifest() -> dict[str, Any]:
        with lock:
            st = load_state()
            prod = st["products"][st["active_product_id"]]
            all_items = prod["photos"] + prod["videos"]
            raw_bytes = sum(int(i["size"]) for i in all_items)
            targets = st.get("target_apps", [])
            multiplier = 1 + len(targets)
            return {
                "strategy": "full_copy_per_app",
                "revision": st["revision"],
                "target_apps": targets,
                "source_bytes": raw_bytes,
                "estimated_phone_bytes": raw_bytes * multiplier,
                "storage_multiplier": float(multiplier),
                "product": prod,
            }

    @app.get("/api/media/{pid}/{filename}")
    def get_media(pid: str, filename: str) -> Response:
        p = media_root / pid / filename
        if not p.exists():
            raise HTTPException(status_code=404, detail="Not found")
        return Response(content=p.read_bytes(), media_type="application/octet-stream")

    return app
