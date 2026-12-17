"""Background WatchFolder autopilot service for zero-drag e-commerce batch sync."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from media_utils import (
    detect_media_kind,
    natural_sort_key,
    process_image_bytes,
    process_video_bytes,
)

if TYPE_CHECKING:
    from config import ConfigManager
    from storage import StorageManager

logger = logging.getLogger("vcam_desktop.watch_folder")


class WatchFolderService:
    """Polls a local folder for new images/videos and auto-imports them deduplicated."""

    def __init__(
        self,
        config_manager: ConfigManager,
        storage: StorageManager,
        on_imported: Callable[[int, str], None] | None = None,
        poll_interval: float = 2.5,
    ) -> None:
        self._config_manager = config_manager
        self._storage = storage
        self._on_imported = on_imported
        self._poll_interval = poll_interval
        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self.last_scan_at: float = 0.0
        self.last_imported_count: int = 0
        self.last_error: str = ""

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(
            target=self._poll_loop, name="VCamWatchFolder", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _poll_loop(self) -> None:
        while not self._stop_ev.is_set():
            cfg = self._config_manager.get_config()
            if cfg.watch_enabled and cfg.watch_folder.strip():
                try:
                    res = self.scan_once()
                    if res["imported"] > 0 and self._on_imported:
                        self._on_imported(res["imported"], res["summary"])
                except Exception as exc:
                    with self._lock:
                        self.last_error = str(exc)
            self._stop_ev.wait(self._poll_interval)

    def _find_or_create_product(self, name: str) -> dict[str, Any]:
        for prod in self._storage.list_products():
            if prod["name"] == name:
                return prod
        return self._storage.create_product(
            name=name, note="WatchFolder 自动创建", activate=True
        )

    def _import_file_to_product(self, product_id: str, file_path: Path) -> bool:
        kind = detect_media_kind(file_path.name)
        if kind is None:
            return False
        raw = file_path.read_bytes()
        if not raw:
            return False

        # Quick raw hash check against existing original/raw uploads plus normalized check below
        raw_sha = hashlib.sha256(raw).hexdigest()
        if self._storage.find_media_by_sha256(product_id, raw_sha) is not None:
            return False

        media_id = uuid.uuid4().hex[:12]
        if kind == "photo":
            stored_name = f"{media_id}.jpg"
            thumb_name = f"{media_id}_thumb.jpg"
            dest = self._storage.media_dir / stored_name
            thumb = self._storage.thumbs_dir / thumb_name
            meta = process_image_bytes(raw, dest, thumb)
            # Check normalized JPEG sha256 against product items to prevent duplicate re-imports
            if self._storage.find_media_by_sha256(product_id, meta["sha256"]) is not None:
                for p in (dest, thumb):
                    try:
                        if p.exists():
                            p.unlink()
                    except OSError:
                        pass
                return False
        else:
            ext = file_path.suffix.lower()
            if ext not in {".mp4", ".mov", ".m4v"}:
                ext = ".mp4"
            stored_name = f"{media_id}{ext}"
            thumb_name = ""
            dest = self._storage.media_dir / stored_name
            meta = process_video_bytes(raw, dest)

        self._storage.add_media(
            media_id=media_id,
            product_id=product_id,
            kind=kind,
            filename=stored_name,
            thumb_filename=thumb_name,
            original_name=file_path.name,
            sha256=meta["sha256"],
            size=meta["size"],
            width=meta["width"],
            height=meta["height"],
            duration=meta["duration"],
        )
        return True

    def scan_once(
        self,
        *,
        folder_override: str | None = None,
        create_subfolders: bool | None = None,
    ) -> dict[str, Any]:
        cfg = self._config_manager.get_config()
        raw_folder = (
            folder_override if folder_override is not None else cfg.watch_folder
        ).strip().strip('"').strip("'")
        use_subfolders = (
            create_subfolders
            if create_subfolders is not None
            else cfg.watch_create_subfolders
        )

        if not raw_folder:
            return {"imported": 0, "skipped_duplicates": 0, "summary": "", "error": ""}

        root = Path(raw_folder).expanduser()
        if not root.exists() or not root.is_dir():
            err = f"监听目录不存在或不可访问: {raw_folder}"
            with self._lock:
                self.last_error = err
            return {"imported": 0, "skipped_duplicates": 0, "summary": "", "error": err}

        imported = 0
        skipped_dups = 0
        buckets: list[tuple[dict[str, Any], list[Path]]] = []

        with self._lock:
            root_files = sorted(
                [p for p in root.iterdir() if p.is_file() and detect_media_kind(p.name)],
                key=lambda p: natural_sort_key(p.name),
            )
            if root_files:
                active = self._storage.get_active_product()
                buckets.append((active, root_files))

            if use_subfolders:
                subdirs = sorted(
                    [d for d in root.iterdir() if d.is_dir()],
                    key=lambda d: natural_sort_key(d.name),
                )
                for sub in subdirs:
                    sub_files = sorted(
                        [
                            p
                            for p in sub.iterdir()
                            if p.is_file() and detect_media_kind(p.name)
                        ],
                        key=lambda p: natural_sort_key(p.name),
                    )
                    if sub_files:
                        prod = self._find_or_create_product(sub.name)
                        buckets.append((prod, sub_files))

            touched_products: list[str] = []
            for prod, files in buckets:
                for fp in files[:200]:
                    if self._import_file_to_product(prod["id"], fp):
                        imported += 1
                        if prod["name"] not in touched_products:
                            touched_products.append(prod["name"])
                    else:
                        skipped_dups += 1

            self.last_scan_at = time.time()
            self.last_imported_count = imported
            self.last_error = ""

        summary = (
            f"自动监听导入 {imported} 个新素材（{', '.join(touched_products)}）"
            if imported > 0
            else ""
        )
        if imported > 0:
            self._storage.record_event("pc", "watch_imported", summary)

        return {
            "imported": imported,
            "skipped_duplicates": skipped_dups,
            "summary": summary,
            "error": "",
        }

    def status(self) -> dict[str, Any]:
        cfg = self._config_manager.get_config()
        sibling_outputs = (
            Path(__file__).resolve().parents[2]
            / "taobao-main-image-studio"
            / "data"
            / "outputs"
        )
        with self._lock:
            return {
                "enabled": cfg.watch_enabled,
                "folder": cfg.watch_folder,
                "create_subfolders": cfg.watch_create_subfolders,
                "last_scan_at": self.last_scan_at,
                "last_imported_count": self.last_imported_count,
                "last_error": self.last_error,
                "suggested_folder": str(sibling_outputs) if sibling_outputs.exists() else "",
            }
