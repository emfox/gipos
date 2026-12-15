"""X11 采集：按 WM_CLASS/标题找窗口，用 XGetImage 抓 ROI。

依赖：libX11（ctypes，不需要 python-xlib）。XShm 优化留到 M2（当前回落 XGetImage）。
窗口发现规则见 docs/capture.md §3，帧结构见 §2。
"""

from __future__ import annotations

import ctypes
import ctypes.util
import re
import threading
from dataclasses import dataclass
from typing import Any, Iterator

import numpy as np

from ..core.errors import CaptureError, CaptureFatal, CaptureUnavailable
from ..profile.store import Profile
from .base import Frame, RoiProvider, now

# ---------------------------------------------------------------- ctypes 绑定

class _LateX11:
    """libX11 延迟加载：import 本模块在 Windows/macOS 上不会因为找不到 libX11 而炸。"""

    def __init__(self) -> None:
        self._lib = None

    def _load(self):
        if self._lib is None:
            try:
                lib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
            except OSError as exc:
                raise CaptureUnavailable(
                    "X11 采集不可用：找不到 libX11（X11 后端仅支持 Linux/X11 桌面；"
                    "其它平台请用 dir/replay 采集）"
                ) from exc
            _bind_x11(lib)
            self._lib = lib
        return self._lib

    def __getattr__(self, name: str):
        return getattr(self._load(), name)


_x11 = _LateX11()

ZPIXMAP = 2
ALL_PLANES = ctypes.c_ulong(-1).value


class _XClassHint(ctypes.Structure):
    # 注意：用 c_void_p 保存原始指针，否则 ctypes 会把 c_char_p 自动转成 bytes，
    # 之后再 XFree 就会释放一个临时缓冲区（会触发 glibc "free(): invalid size"）。
    _fields_ = [("res_name", ctypes.c_void_p), ("res_class", ctypes.c_void_p)]


class _XWindowAttributes(ctypes.Structure):
    # 只声明到 map_state 为止；后续字段不需要
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("klass", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        # 后面还有 Screen* 等字段；Xlib 会按完整的 XWindowAttributes 写入，
        # 结构体声明短了就会写穿栈（表现为退出时 segfault）。这里留足余量。
        ("_pad", ctypes.c_byte * 256),
    ]


class _XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
    ]


_XErrorHandler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


class _XErrorEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("resourceid", ctypes.c_ulong),
        ("serial", ctypes.c_ulong),
        ("error_code", ctypes.c_ubyte),
        ("request_code", ctypes.c_ubyte),
        ("minor_code", ctypes.c_ubyte),
    ]

def _bind_x11(lib) -> None:
    """给 libX11 的函数设 argtypes/restype（首次使用时调用）。"""
    lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    lib.XOpenDisplay.restype = ctypes.c_void_p
    lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    lib.XCloseDisplay.restype = ctypes.c_int
    lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    lib.XDefaultRootWindow.restype = ctypes.c_ulong
    lib.XQueryTree.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
        ctypes.POINTER(ctypes.c_uint),
    ]
    lib.XQueryTree.restype = ctypes.c_int
    lib.XFree.argtypes = [ctypes.c_void_p]
    lib.XFree.restype = ctypes.c_int
    lib.XGetClassHint.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(_XClassHint),
    ]
    lib.XGetClassHint.restype = ctypes.c_int
    lib.XFetchName.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_char_p)]
    lib.XFetchName.restype = ctypes.c_int
    lib.XGetGeometry.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_uint),
        ctypes.POINTER(ctypes.c_uint),
        ctypes.POINTER(ctypes.c_uint),
        ctypes.POINTER(ctypes.c_uint),
    ]
    lib.XGetGeometry.restype = ctypes.c_int
    lib.XGetWindowAttributes.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(_XWindowAttributes),
    ]
    lib.XGetWindowAttributes.restype = ctypes.c_int
    lib.XGetImage.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_ulong,
        ctypes.c_int,
    ]
    lib.XGetImage.restype = ctypes.POINTER(_XImage)
    lib.XDestroyImage.argtypes = [ctypes.POINTER(_XImage)]
    lib.XDestroyImage.restype = ctypes.c_int
    lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XSync.restype = ctypes.c_int
    lib.XSetErrorHandler.argtypes = [_XErrorHandler]
    lib.XSetErrorHandler.restype = ctypes.c_void_p
    lib.XInitThreads.restype = ctypes.c_int

    _xinit = getattr(lib, "XInitThreads", None)
    if _xinit is not None:
        _xinit()




class _Trap:
    """把 Xlib 的异步错误截下来，避免默认处理直接退出进程。"""

    def __init__(self) -> None:
        self.errors: list[int] = []
        self._handler = _XErrorHandler(self._on_error)
        self._prev = _x11.XSetErrorHandler(self._handler)

    def _on_error(self, _display: ctypes.c_void_p, event: ctypes.c_void_p) -> int:
        code = 0
        if event:
            code = ctypes.cast(event, ctypes.POINTER(_XErrorEvent)).contents.error_code
        self.errors.append(int(code))
        return 0

    def check(self, display: ctypes.c_void_p, what: str) -> None:
        _x11.XSync(display, 0)
        if self.errors:
            codes = sorted(set(self.errors))
            self.errors.clear()
            raise CaptureUnavailable(f"X11 error while {what}: codes {codes}")


_TRAP: _Trap | None = None
_TRAP_LOCK = threading.Lock()


def _trap() -> _Trap:
    global _TRAP
    with _TRAP_LOCK:
        if _TRAP is None:
            _TRAP = _Trap()
        return _TRAP


def bytes_to_rgb(
    raw: bytes,
    width: int,
    height: int,
    bytes_per_line: int,
    bits_per_pixel: int,
    byte_order: int,
    red_mask: int,
    green_mask: int,
    blue_mask: int,
) -> np.ndarray:
    """把 XImage 的原始字节转成 HxWx3 uint8 RGB。

    纯函数：不碰 ctypes/Xlib，便于用构造数据做单元测试。
    """
    if bits_per_pixel == 32:
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(height, bytes_per_line)
        flat = np.ascontiguousarray(arr[:, : width * 4])
        words = flat.view(np.uint32).astype(np.uint32)
    elif bits_per_pixel == 24:
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(height, bytes_per_line)[:, : width * 3]
        triplets = arr.reshape(height, width, 3).astype(np.uint32)
        if byte_order == 0:  # LSBFirst: 字节顺序 B, G, R
            words = triplets[:, :, 0] | (triplets[:, :, 1] << 8) | (triplets[:, :, 2] << 16)
        else:
            words = triplets[:, :, 2] | (triplets[:, :, 1] << 8) | (triplets[:, :, 0] << 16)
    elif bits_per_pixel == 16:
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(height, bytes_per_line)
        flat = np.ascontiguousarray(arr[:, : width * 2])
        words = flat.view(np.uint16).astype(np.uint32)
    else:
        raise CaptureFatal(f"unsupported bits_per_pixel: {bits_per_pixel}")

    if byte_order != 0 and bits_per_pixel == 32:
        words = words.byteswap()

    out = np.zeros((height, width, 3), dtype=np.uint8)
    for idx, mask in enumerate((red_mask, green_mask, blue_mask)):
        mask = int(mask)
        if mask == 0:
            continue
        shift, bits = _mask_shift(mask)
        channel = (words & np.uint32(mask)) >> np.uint32(shift)
        channel = channel.astype(np.uint32)
        if bits < 8:
            channel = channel * (255 // ((1 << bits) - 1))
        elif bits > 8:
            channel = channel >> (bits - 8)
        out[:, :, idx] = np.minimum(channel, 255).astype(np.uint8)
    return out


def _ximage_to_rgb(image_ptr: ctypes.POINTER(_XImage)) -> np.ndarray:
    img = image_ptr.contents
    raw = ctypes.string_at(img.data, img.bytes_per_line * img.height)
    return bytes_to_rgb(
        raw,
        int(img.width),
        int(img.height),
        int(img.bytes_per_line),
        int(img.bits_per_pixel),
        int(img.byte_order),
        int(img.red_mask),
        int(img.green_mask),
        int(img.blue_mask),
    )


def _mask_shift(mask: int) -> tuple[int, int]:
    """返回 (右移位数, 该通道的位宽)。

    注意第二个值是**位宽**（如 0xff0000 → 8），不是掩膜值本身——
    之前返回 mask>>shift 会让 `channel >> (bits-8)` 变成 >>247，整条通道被清零。
    """
    if mask == 0:
        return (0, 0)
    shift = (mask & -mask).bit_length() - 1
    return (shift, mask.bit_count())


@dataclass(frozen=True)
class WindowInfo:
    window: int
    cls: str
    title: str
    width: int
    height: int
    viewable: bool = True
    input_only: bool = False
    depth: int = 24

    def label(self) -> str:
        return f"{self.cls or '?'} [{self.title or '-'}] {self.width}x{self.height}"

    @property
    def capturable(self) -> bool:
        return self.viewable and not self.input_only and self.depth in (24, 32) and self.width > 0


class X11Provider(RoiProvider):
    name = "x11"

    def __init__(
        self,
        window_hint_regex: str = "(?i)(yuan.?shen|genshin|steam_app_)",
        window_title_regex: str = "原神",
        window_id: int = 0,
        fps: float = 2.0,
    ) -> None:
        self.window_hint_regex = window_hint_regex
        self.window_title_regex = window_title_regex
        self.window_id = window_id
        self.fps = max(0.2, float(fps))
        self._display: int | None = None
        self._profile: Profile | None = None
        self._window: WindowInfo | None = None
        self._closed = False
        self._index = 0
        self.window_candidates: list[WindowInfo] = []
        self.log: Any = None  # 可选：core.events.EventLog

    # ---------- 生命周期 ----------

    def open(self, profile: Profile) -> None:
        display = _x11.XOpenDisplay(None)
        if not display:
            raise CaptureFatal("cannot open X display (is DISPLAY set?)")
        self._display = display
        self._profile = profile
        self._closed = False
        self._window = self._find_window()

    def close(self) -> None:
        self._closed = True
        if self._display:
            _x11.XCloseDisplay(self._display)
            self._display = None

    # ---------- 窗口发现 ----------

    def _find_window(self) -> WindowInfo:
        assert self._display
        candidates = self._list_windows()
        self.window_candidates = candidates
        if self.window_id:
            for win in candidates:
                if win.window == self.window_id:
                    return win
            raise CaptureUnavailable(f"window id {self.window_id} not found among {len(candidates)} windows")

        cls_re = re.compile(self.window_hint_regex, re.IGNORECASE) if self.window_hint_regex else None
        title_re = re.compile(self.window_title_regex, re.IGNORECASE) if self.window_title_regex else None
        best: tuple[int, int, WindowInfo] | None = None
        for win in candidates:
            score = 0
            if cls_re is not None and win.cls and cls_re.search(win.cls):
                score += 2
            if title_re is not None and win.title and title_re.search(win.title):
                score += 1
            if score == 0:
                continue
            key = (score, win.width * win.height, win)
            if best is None or key[:2] > best[:2]:
                best = key
        if best is None:
            labels = ", ".join(w.label() for w in candidates[:8]) or "none"
            raise CaptureUnavailable(f"no window matches; candidates: {labels}")
        return best[2]

    def _list_windows(self) -> list[WindowInfo]:
        assert self._display
        trap = _trap()
        root = _x11.XDefaultRootWindow(self._display)
        root_ret = ctypes.c_ulong()
        parent_ret = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        n_children = ctypes.c_uint()
        ok = _x11.XQueryTree(
            self._display,
            root,
            ctypes.byref(root_ret),
            ctypes.byref(parent_ret),
            ctypes.byref(children),
            ctypes.byref(n_children),
        )
        trap.check(self._display, "query tree")
        if not ok:
            raise CaptureUnavailable("XQueryTree failed")
        out: list[WindowInfo] = []
        try:
            for i in range(n_children.value):
                win = int(children[i])
                info = self._describe_window(win)
                if info is not None and info.capturable:
                    out.append(info)
        finally:
            if children:
                _x11.XFree(children)
        return out

    def _describe_window(self, win: int) -> WindowInfo | None:
        assert self._display
        trap = _trap()
        cls = ""
        # 调用方分配 XClassHint 结构，Xlib 只填两个字符串指针；只需 XFree 字符串本身。
        hint = _XClassHint()
        if _x11.XGetClassHint(self._display, win, ctypes.byref(hint)):
            try:
                if hint.res_class:
                    cls = ctypes.cast(hint.res_class, ctypes.c_char_p).value.decode("utf-8", "replace")
                elif hint.res_name:
                    cls = ctypes.cast(hint.res_name, ctypes.c_char_p).value.decode("utf-8", "replace")
            finally:
                for ptr in (hint.res_class, hint.res_name):
                    if ptr:
                        _x11.XFree(ptr)
        name = ctypes.c_char_p()
        title = ""
        if _x11.XFetchName(self._display, win, ctypes.byref(name)):
            try:
                if name.value:
                    title = name.value.decode("utf-8", "replace")
            finally:
                if name:
                    _x11.XFree(name)
        root_ret = ctypes.c_ulong()
        x = ctypes.c_int()
        y = ctypes.c_int()
        w = ctypes.c_uint()
        h = ctypes.c_uint()
        bw = ctypes.c_uint()
        depth = ctypes.c_uint()
        ok = _x11.XGetGeometry(
            self._display,
            win,
            ctypes.byref(root_ret),
            ctypes.byref(x),
            ctypes.byref(y),
            ctypes.byref(w),
            ctypes.byref(h),
            ctypes.byref(bw),
            ctypes.byref(depth),
        )
        try:
            trap.check(self._display, "describe window")
        except CaptureUnavailable:
            return None
        if not ok:
            return None
        attrs = _XWindowAttributes()
        viewable = True
        input_only = False
        depth = int(depth.value)
        if _x11.XGetWindowAttributes(self._display, win, ctypes.byref(attrs)):
            viewable = attrs.map_state == 2  # IsViewable
            input_only = attrs.klass == 2  # InputOnly
            depth = attrs.depth
        return WindowInfo(
            window=win,
            cls=cls,
            title=title,
            width=int(w.value),
            height=int(h.value),
            viewable=viewable,
            input_only=input_only,
            depth=depth,
        )

    # ---------- 抓帧 ----------

    def _capture_once(self) -> Frame:
        started = now()[0]
        assert self._display and self._profile and self._window
        roi = self._profile.roi
        win = self._window
        if roi.x + roi.w > win.width or roi.y + roi.h > win.height:
            raise CaptureError(
                "ROI out of bounds",
                roi=roi.to_json(),
                client_size=(win.width, win.height),
            )
        trap = _trap()
        image_ptr = _x11.XGetImage(
            self._display, win.window, roi.x, roi.y, roi.w, roi.h, ALL_PLANES, ZPIXMAP
        )
        trap.check(self._display, "XGetImage")
        if not image_ptr:
            raise CaptureUnavailable("XGetImage returned NULL (window gone?)")
        try:
            rgb = self._image_to_rgb(image_ptr)
        finally:
            _x11.XDestroyImage(image_ptr)
        ts_mono, ts_wall = now()
        capture_ms = (ts_mono - started) * 1000.0
        self._index += 1
        meta = {
            "provider": self.name,
            "client_size": (win.width, win.height),
            "roi": (roi.x, roi.y, roi.w, roi.h),
            "window": win.label(),
            "index": self._index,
            "scale_hint": None,
            "source_path": None,
            "capture_ms": round(capture_ms, 3),
        }
        return Frame(ts_mono=ts_mono, ts_wall=ts_wall, image=rgb, meta=meta)

    _image_to_rgb = staticmethod(_ximage_to_rgb)

    def frames(self) -> Iterator[Frame]:
        """阻塞产出帧。瞬时错误（窗口消失/抓帧失败）内部退避，不终结生成器。"""
        period = 1.0 / self.fps
        next_at = now()[0]
        backoff = 0.2
        while not self._closed:
            next_at += period
            try:
                frame = self._capture_once()
                backoff = 0.2
                yield frame
            except CaptureUnavailable as exc:
                self._report("capture.timeout", error=str(exc))
                if self._display is None:
                    return
                try:
                    self._window = self._find_window()
                except CaptureUnavailable as exc2:
                    self._report("capture.no_window", candidates=exc2.detail.get("candidates"))
                _sleep(backoff)
                backoff = min(backoff * 2, 2.0)
                next_at = now()[0]
                continue
            sleep_for = next_at - now()[0]
            if sleep_for > 0:
                _sleep(sleep_for)

    def _report(self, event: str, **fields: Any) -> None:
        if self.log is not None:
            try:
                self.log.emit(event, **fields)
            except Exception:  # 日志失败不能影响采集
                pass

    # ---------- 标定用：整窗抓一帧 ----------

    def grab_full(self, window: "WindowInfo | None" = None) -> np.ndarray:
        """抓整窗一帧（RGB），供 calibrate 使用。未 open 时按当前配置找窗口。"""
        if self._display is None:
            self._display = _x11.XOpenDisplay(None)
            if not self._display:
                raise CaptureFatal("cannot open X display (is DISPLAY set?)")
        win = window or self._window
        if win is None:
            win = self._find_window()
            self._window = win
        trap = _trap()
        image_ptr = _x11.XGetImage(
            self._display, win.window, 0, 0, win.width, win.height, ALL_PLANES, ZPIXMAP
        )
        trap.check(self._display, "XGetImage(full)")
        if not image_ptr:
            raise CaptureUnavailable("XGetImage returned NULL for full window")
        try:
            return self._image_to_rgb(image_ptr)
        finally:
            _x11.XDestroyImage(image_ptr)

    def find_window(self) -> WindowInfo:
        if self._display is None:
            self._display = _x11.XOpenDisplay(None)
            if not self._display:
                raise CaptureFatal("cannot open X display (is DISPLAY set?)")
        self._window = self._find_window()
        return self._window

    def describe(self) -> dict[str, Any]:
        win = self._window
        return {
            "provider": self.name,
            "window": win.label() if win else None,
            "window_id": win.window if win else None,
            "client_size": (win.width, win.height) if win else None,
            "roi": self._profile.roi.to_json() if self._profile else None,
            "fps": self.fps,
            "candidates": [w.label() for w in self.window_candidates[:8]],
        }


def _sleep(seconds: float) -> None:
    import time

    time.sleep(seconds)
