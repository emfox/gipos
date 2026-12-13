"""瓦片端口：按需下载、磁盘缓存、格式嗅探。

契约见 docs/interfaces.md §5；缓存规则见 docs/geo.md §2.4 与 requirements FR-6/FR-19。

要点：
- `tile_nowait` **绝不阻塞**（定位线程不能被网络卡住）
- 缓存键不含扩展名（站点扩展名不可信，实测 level 10 是 WebP 却叫 .png）
- 解码顺序：PNG 用自带解码器；WebP/JPEG 用 Pillow（可选依赖），缺失时视为不可用
"""

from __future__ import annotations

import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import numpy as np

from ..core.errors import MapError
from ..core.events import EventLog
from ..core.png import PNGError, read_png
from .regions import Region

TILE_SIZE = 256

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_RIFF = b"RIFF"
_JPEG = b"\xff\xd8\xff"


def sniff_format(data: bytes) -> str:
    """按 magic bytes 判断格式：png | webp | jpeg | unknown。"""
    if data.startswith(_PNG_MAGIC):
        return "png"
    if data.startswith(_RIFF) and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(_JPEG):
        return "jpeg"
    return "unknown"


def is_placeholder_tile(image: np.ndarray) -> bool:
    """识别站点返回的纯红占位瓦片（区域外/未绘制区域）。"""
    arr = np.asarray(image)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return False
    h, w = arr.shape[:2]
    patch = arr[max(0, h // 2 - 8) : h // 2 + 8, max(0, w // 2 - 8) : w // 2 + 8]
    if patch.size == 0:
        return False
    c = patch.reshape(-1, 3).mean(axis=0)
    return bool(c[0] > 180 and c[1] < 90 and c[2] < 90)


def decode_image(data: bytes) -> np.ndarray:
    """解码成 HxWx3 uint8 RGB。"""
    kind = sniff_format(data)
    if kind == "png":
        # 有 Pillow 就走 C 解码（实测 0.48 ms/瓦片，自带解码器 9.3 ms）
        try:
            return _decode_with_pillow(data, "png")
        except ImportError:
            pass
        except Exception:
            pass  # Pillow 解不了就回落，不把错误提前抛出
        try:
            return read_png_bytes(data)
        except PNGError as exc:
            raise MapError(f"bad PNG tile: {exc}") from exc
    if kind in ("webp", "jpeg"):
        return _decode_with_pillow(data, kind)
    raise MapError(f"unknown tile format (magic={data[:4]!r})")


def read_png_bytes(data: bytes) -> np.ndarray:
    import tempfile

    from ..core.png import read_png

    with tempfile.NamedTemporaryFile(suffix=".png", delete=True) as fh:
        fh.write(data)
        fh.flush()
        return read_png(fh.name)


def _decode_with_pillow(data: bytes, kind: str) -> np.ndarray:
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - 环境相关
        raise MapError(f"{kind} tile needs Pillow (optional dependency)") from exc
    import io

    with Image.open(io.BytesIO(data)) as img:
        return np.asarray(img.convert("RGB"), dtype=np.uint8).copy()


@dataclass
class TileStats:
    hits: int = 0
    misses: int = 0
    fetched: int = 0
    failed: int = 0
    bytes: int = 0
    formats: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "fetched": self.fetched,
            "failed": self.failed,
            "bytes": self.bytes,
            "formats": dict(self.formats),
        }


class TileProvider:
    """按 region + zoom 取瓦片；缓存落磁盘，解码结果按需 LRU。"""

    def __init__(
        self,
        regions: dict[str, Region],
        tile_url_template: str,
        level_offset: int,
        cache_dir: str | Path,
        epoch: str,
        *,
        timeout: float = 5.0,
        workers: int = 2,
        sniff: bool = True,
        max_memory_tiles: int = 64,
        cache_limit_mb: float = 1024.0,
        cache_readonly: bool = False,
        log: EventLog | None = None,
        opener: Any | None = None,
    ) -> None:
        if "{" not in tile_url_template:
            raise MapError("tile_url_template must be a format string")
        self.regions = regions
        self.template = tile_url_template
        self.level_offset = level_offset
        self.cache_dir = Path(cache_dir) / epoch
        self.epoch = epoch
        self.timeout = timeout
        self.sniff = sniff
        self.log = log
        self.stats = TileStats()
        self.cache_limit_mb = float(cache_limit_mb)
        self.cache_readonly = bool(cache_readonly)
        self.evicted = 0
        self._stores_since_check = 0
        self._opener = opener or urllib.request.urlopen
        self._pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="tile")
        self._lock = threading.Lock()
        self._inflight: set[tuple[str, int, int, int]] = set()
        self._memory: dict[tuple[str, int, int, int], np.ndarray] = {}
        self._memory_order: list[tuple[str, int, int, int]] = []
        self._max_memory = max(1, max_memory_tiles)
        self.missing_ttl = 600.0  # 404 的“空瓦片”记录 10 分钟，避免反复请求
        self._closed = False

    # ---------- 路径与 URL ----------

    def level_for(self, z: int) -> int:
        return z + self.level_offset

    def url_for(self, region_id: str, z: int, x: int, y: int) -> str:
        region = self._region(region_id)
        return self.template.format(
            code=region.code, level=self.level_for(z), x=x, y=y, ext=region.extension
        )

    def cache_path(self, region_id: str, z: int, x: int, y: int) -> Path:
        # 不同 region 的同一 z/x/y 可能内容不同（地下 vs 地表），必须带 region
        return self.cache_dir / region_id / f"z{z}" / f"{x}_{y}"

    def _missing_marker(self, region_id: str, z: int, x: int, y: int) -> Path:
        return self.cache_path(region_id, z, x, y).with_suffix(".missing")

    def _region(self, region_id: str) -> Region:
        try:
            return self.regions[region_id]
        except KeyError as exc:
            raise MapError(f"unknown region: {region_id}") from exc

    # ---------- 读瓦片 ----------

    def tile_nowait(self, region_id: str, z: int, x: int, y: int) -> np.ndarray | None:
        """已缓存/内存中 → 返回；否则返回 None 并在后台下载。"""
        self._region(region_id)
        key = (region_id, z, x, y)
        with self._lock:
            cached = self._memory.get(key)
            if cached is not None:
                self.stats.hits += 1
                return cached
        path = self.cache_path(region_id, z, x, y)
        marker = self._missing_marker(region_id, z, x, y)
        if marker.exists():
            try:
                import time as _time

                if _time.time() - marker.stat().st_mtime < self.missing_ttl:
                    return None
            except OSError:
                pass
            marker.unlink(missing_ok=True)
        if path.exists():
            try:
                image = decode_image(path.read_bytes())
            except (MapError, OSError) as exc:
                self._warn("map.tile_missing", z=z, x=x, y=y, error=str(exc))
                path.unlink(missing_ok=True)
            else:
                self.stats.hits += 1
                self._remember(key, image)
                return self._validate(image)
        with self._lock:
            self.stats.misses += 1
        self.prefetch(region_id, z, [(x, y)])
        return None

    def prefetch(self, region_id: str, z: int, tiles: Iterable[tuple[int, int]]) -> None:
        self._region(region_id)
        if self._closed:
            return
        for x, y in tiles:
            key = (region_id, z, x, y)
            with self._lock:
                if key in self._inflight or key in self._memory:
                    continue
                if self.cache_path(region_id, z, x, y).exists():
                    continue
                self._inflight.add(key)
            self._pool.submit(self._fetch, key)

    def tile_blocking(self, region_id: str, z: int, x: int, y: int, timeout: float = 5.0) -> np.ndarray:
        """同步取（标定/离线建缓存用）。不触发后台预取，避免同一块瓦片下载两次。"""
        self._region(region_id)
        key = (region_id, z, x, y)
        with self._lock:
            cached = self._memory.get(key)
        if cached is not None:
            return cached
        path = self.cache_path(region_id, z, x, y)
        marker = self._missing_marker(region_id, z, x, y)
        if marker.exists():
            try:
                import time as _time

                if _time.time() - marker.stat().st_mtime < self.missing_ttl:
                    return None
            except OSError:
                pass
            marker.unlink(missing_ok=True)
        if path.exists():
            image = decode_image(path.read_bytes())
            self._remember(key, image)
            return self._validate(image)
        data = self._download(self.url_for(region_id, z, x, y), timeout)
        return self._store(region_id, z, x, y, data)

    # ---------- 下载 ----------

    def _fetch(self, key: tuple[str, int, int, int]) -> None:
        region_id, z, x, y = key
        try:
            url = self.url_for(region_id, z, x, y)
            data = self._download(url, self.timeout)
            self._store(region_id, z, x, y, data)
        except (MapError, OSError, urllib.error.URLError) as exc:
            with self._lock:
                self.stats.failed += 1
            try:
                marker = self._missing_marker(region_id, z, x, y)
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
            except OSError:
                pass
            self._warn("map.tile_missing", z=z, x=x, y=y, error=str(exc))
        finally:
            with self._lock:
                self._inflight.discard(key)

    def _download(self, url: str, timeout: float) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": "gipos/0.1"})
        with self._opener(request, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                raise MapError(f"HTTP {resp.status} for {url}")
            data = resp.read()
        with self._lock:
            self.stats.fetched += 1
            self.stats.bytes += len(data)
            kind = sniff_format(data) if self.sniff else "?"
            self.stats.formats[kind] = self.stats.formats.get(kind, 0) + 1
        return data

    def _store(self, region_id: str, z: int, x: int, y: int, data: bytes) -> np.ndarray:
        image = decode_image(data)
        image = self._validate(image)
        path = self.cache_path(region_id, z, x, y)
        if self.cache_readonly:
            # 只读模式：只进内存缓存，不写盘（FR-19）
            self._remember((region_id, z, x, y), image)
            return image
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            self._maybe_enforce_limit()
        except OSError as exc:
            self.cache_readonly = True
            self._warn("map.cache_readonly", dir=str(path.parent), error=str(exc))
        self._remember((region_id, z, x, y), image)
        return image

    @staticmethod
    def _validate(image: np.ndarray) -> np.ndarray:
        if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
            raise MapError(f"bad tile shape: {image.shape} {image.dtype}")
        if image.shape[0] > TILE_SIZE or image.shape[1] > TILE_SIZE:
            raise MapError(f"tile larger than {TILE_SIZE}: {image.shape}")
        if is_placeholder_tile(image):
            # 站点对"没有内容的格子"返回纯红占位图（HTTP 200，std≈120，能骗过空白检测）。
            # 实测在蒙德城外一片红，拼进画布会让匹配全是噪声。
            raise MapError("placeholder tile")
        return image

    def _remember(self, key: tuple[str, int, int, int], image: np.ndarray) -> None:
        with self._lock:
            self._memory[key] = image
            if key in self._memory_order:
                self._memory_order.remove(key)
            self._memory_order.append(key)
            while len(self._memory_order) > self._max_memory:
                old = self._memory_order.pop(0)
                self._memory.pop(old, None)

    # ---------- 缓存治理（FR-19） ----------

    def cache_stats(self) -> dict[str, float]:
        files = 0
        total = 0
        if self.cache_dir.exists():
            for path in self.cache_dir.rglob("*"):
                if path.is_file():
                    files += 1
                    total += path.stat().st_size
        return {"files": float(files), "bytes": float(total), "mb": total / (1024 * 1024)}

    def _maybe_enforce_limit(self) -> None:
        self._stores_since_check += 1
        if self._stores_since_check < 24:
            return
        self._stores_since_check = 0
        self._enforce_limit()

    def _enforce_limit(self) -> int:
        """超过 cache_limit_mb 就按 mtime 从旧到新删（瓦片缓存可整目录重建）。"""
        if not self.cache_dir.exists():
            return 0
        entries = [(p, p.stat().st_mtime, p.stat().st_size) for p in self.cache_dir.rglob("*") if p.is_file()]
        total = sum(size for _p, _m, size in entries)
        limit = self.cache_limit_mb * 1024 * 1024
        if total <= limit:
            return 0
        entries.sort(key=lambda item: item[1])  # 最旧先删
        removed = 0
        for path, _mtime, size in entries:
            if total <= limit:
                break
            try:
                path.unlink()
                total -= size
                removed += 1
            except OSError:
                continue
        if removed:
            self.evicted += removed
            self._warn("map.cache_evicted", count=removed, limit_mb=self.cache_limit_mb)
        return removed

    # ---------- 生命周期 ----------

    def close(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    def cache_size_mb(self) -> float:
        total = 0
        if not self.cache_dir.exists():
            return 0.0
        for path in self.cache_dir.rglob("*"):
            if path.is_file():
                total += path.stat().st_size
        return total / (1024 * 1024)

    def _warn(self, event: str, **fields: Any) -> None:
        if self.log is not None:
            try:
                self.log.emit(event, **fields)
            except Exception:
                pass
