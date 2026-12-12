"""frame 注册表。定义见 docs/geo.md §2。"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import MapError


@dataclass(frozen=True)
class FrameSpec:
    name: str
    unit: str
    x_axis: str
    y_axis: str
    k0_m_per_px: float  # zoom 0 下 米/画布像素


FRAMES: dict[str, FrameSpec] = {
    "genshin-map": FrameSpec(
        name="genshin-map",
        unit="m",
        x_axis="east",
        y_axis="north",
        k0_m_per_px=0.7489,
    ),
}


def get_frame(name: str) -> FrameSpec:
    try:
        return FRAMES[name]
    except KeyError as exc:
        raise MapError(f"unknown frame: {name!r}") from exc
