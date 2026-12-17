"""V5: Zero-Drag WatchFolder Autopilot + Responsive Mobile Web Remote."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v"}


def _nat_key(name: str) -> list[tuple[int, int | str]]:
    return [
        (0, int(p)) if p.isdigit() else (1, p.lower())
        for p in re.split(r"(\d+)", name)
        if p
    ]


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


class WatchScanBody(BaseModel):
    folder_path: str


def create_version_app(data_dir: Path) -> FastAPI:
    data_dir = Path(data_dir).resolve()
    cas_dir = data_dir / "cas"
    cas_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "v5_state.json"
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

    def find_or_create_product(st: dict[str, Any], name: str) -> dict[str, Any]:
        for prod in st["products"].values():
            if prod["name"] == name:
                return prod
        pid = uuid.uuid4().hex[:10]
        prod = {
            "id": pid,
            "name": name,
            "note": "WatchFolder 自动导入",
            "photo_cursor": 0,
            "video_cursor": 0,
            "photos": [],
            "videos": [],
        }
        st["products"][pid] = prod
        st["active_product_id"] = pid
        return prod

    meta_path = Path(__file__).resolve().parent / "version_meta.json"
    version_meta = json.loads(meta_path.read_text(encoding="utf-8"))

    app = FastAPI(title="VCam V5 WatchFolder Autopilot")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": "v5_watchfolder_autopilot"}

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
            for uf in files:
                raw = await uf.read()
                name = uf.filename or "file.bin"
                ext = Path(name).suffix.lower() or ".jpg"
                kind = "video" if ext in VIDEO_EXTS else "photo"
                sha = hashlib.sha256(raw).hexdigest()
                cas_name = f"{sha}{ext}"
                if not (cas_dir / cas_name).exists():
                    (cas_dir / cas_name).write_bytes(raw)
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

    @app.post("/api/v5/watch/scan")
    def watch_scan(body: WatchScanBody) -> dict[str, Any]:
        root = Path(body.folder_path)
        if not root.exists() or not root.is_dir():
            raise HTTPException(status_code=400, detail="Watch folder missing")
        with lock:
            st = load_state()
            imported = 0
            skipped_dups = 0
            buckets: list[tuple[str, list[Path]]] = []

            root_files = sorted(
                [p for p in root.iterdir() if p.is_file() and p.suffix.lower() in (IMAGE_EXTS | VIDEO_EXTS)],
                key=lambda p: _nat_key(p.name),
            )
            if root_files:
                buckets.append((root.name, root_files))

            for sub in sorted([d for d in root.iterdir() if d.is_dir()], key=lambda d: _nat_key(d.name)):
                sub_files = sorted(
                    [p for p in sub.iterdir() if p.is_file() and p.suffix.lower() in (IMAGE_EXTS | VIDEO_EXTS)],
                    key=lambda p: _nat_key(p.name),
                )
                if sub_files:
                    buckets.append((sub.name, sub_files))

            for pname, paths in buckets:
                prod = find_or_create_product(st, pname)
                existing_hashes = {x["sha256"] for x in (prod["photos"] + prod["videos"])}
                for fp in paths:
                    raw = fp.read_bytes()
                    sha = hashlib.sha256(raw).hexdigest()
                    if sha in existing_hashes:
                        skipped_dups += 1
                        continue
                    ext = fp.suffix.lower()
                    kind = "video" if ext in VIDEO_EXTS else "photo"
                    cas_name = f"{sha}{ext}"
                    if not (cas_dir / cas_name).exists():
                        (cas_dir / cas_name).write_bytes(raw)
                    item = {
                        "id": uuid.uuid4().hex[:10],
                        "kind": kind,
                        "cas_key": cas_name,
                        "original_name": fp.name,
                        "sha256": sha,
                        "size": len(raw),
                        "created_at": time.time(),
                    }
                    prod["photos" if kind == "photo" else "videos"].append(item)
                    existing_hashes.add(sha)
                    imported += 1
            if imported > 0:
                st["revision"] += 1
            save_state(st)
            return {
                "imported": imported,
                "skipped_duplicates": skipped_dups,
                "product_count": len(st["products"]),
                "revision": st["revision"],
            }

    @app.get("/api/v5/products")
    def list_products() -> dict[str, Any]:
        with lock:
            st = load_state()
            return {"products": list(st["products"].values()), "active_id": st["active_product_id"]}

    @app.get("/mobile", response_class=HTMLResponse)
    def mobile_remote() -> str:
        return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>VCam 手机导播遥控</title></head>
<body style="font-family:sans-serif;padding:20px;max-width:460px;margin:auto;">
<h2>VCamSync 移动导播台</h2>
<p>当前支持快速切换待拍图片与商品包。</p>
</body></html>"""

    return app
