"""离线底图包：直接读一个"瓦片目录"，完全不联网。

布局与在线缓存一致（`docs/interfaces.md §5`）：
    <root>/<region_id>/z{z}/{x}_{y}       # 无扩展名，按 magic bytes 嗅探

用途：
- 无网/CI 跑定位回归（`gipos run --source genshin-x11 --tile-pack DIR`）
- 把 `~/.cache/gipos/tiles` 整个拷走就是一份可用离线包
"""

from __future__ import annotations

from pathlib import Path

from ..core.errors import MapError
from .regions import Region
from .tiles import TileProvider


class OfflineTileProvider(TileProvider):
    """只读本地目录；缺瓦片直接当"没有"，不重试也不写盘。"""

    def __init__(
        self,
        regions: dict[str, Region],
        root: str | Path,
        level_offset: int = 13,
        *,
        epoch: str = "offline",
        log=None,
        max_memory_tiles: int = 2048,
    ) -> None:
        root_path = Path(root)
        if not root_path.is_dir():
            raise MapError(f"offline pack not found: {root_path}")
        super().__init__(
            regions=regions,
            tile_url_template="offline://{code}/{level}/{x}_{y}",
            level_offset=level_offset,
            cache_dir=root_path.parent,
            epoch="",  # 让 cache_dir 直接等于 root（见下）
            timeout=0.1,
            workers=1,
            cache_readonly=True,
            log=log,
            max_memory_tiles=max_memory_tiles,
        )
        # TileProvider 会把 epoch 拼在 cache_dir 后面；离线包不需要这一层
        self.cache_dir = root_path
        self.epoch = epoch

    def url_for(self, region_id: str, z: int, x: int, y: int) -> str:
        return f"offline:{region_id}/z{z}/{x}_{y}"

    def prefetch(self, region_id: str, z: int, tiles) -> None:
        return None  # 离线包不下载

    def _download(self, url: str, timeout: float) -> bytes:  # pragma: no cover - 不允许联网
        raise MapError(f"offline pack cannot download: {url}")

    def tile_blocking(self, region_id: str, z: int, x: int, y: int, timeout: float = 5.0):
        self._region(region_id)
        path = self.cache_path(region_id, z, x, y)
        if not path.exists():
            raise MapError(f"tile not in offline pack: {path}")
        from .tiles import decode_image

        image = self._validate(decode_image(path.read_bytes()))
        self._remember((region_id, z, x, y), image)
        return image

    def describe(self) -> dict:
        return {"provider": "offline-pack", "root": str(self.cache_dir), "epoch": self.epoch}
