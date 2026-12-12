"""错误码与异常。命令行退出码见 docs/interfaces.md §8。"""

from __future__ import annotations

# 退出码：与规范一致，0 成功、1 参数错误、2..7 分别对应下面的错误类
EXIT_OK = 0
EXIT_USAGE = 1


class GiposError(Exception):
    """所有可预期错误的基类。"""

    code = "E_INTERNAL"

    def __init__(self, message: str, **detail: object) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail

    @property
    def exit_code(self) -> int:
        return _EXIT_CODES[self.code]


class UsageError(GiposError):
    code = "E_USAGE"


class ConfigError(GiposError):
    code = "E_CONFIG"


class ProfileError(GiposError):
    code = "E_PROFILE"


class CaptureError(GiposError):
    code = "E_CAPTURE"


class CaptureFatal(CaptureError):
    """不可恢复：provider 必须重建（docs/interfaces.md §4）。"""


class CaptureUnavailable(CaptureError):
    """暂时不可用：窗口不在、抓帧超时。上层退避重试。"""


class MapError(GiposError):
    code = "E_MAP"


class BusError(GiposError):
    code = "E_BUS"


_EXIT_CODES = {
    "E_USAGE": EXIT_USAGE,
    "E_CONFIG": 2,
    "E_PROFILE": 3,
    "E_CAPTURE": 4,
    "E_MAP": 5,
    "E_BUS": 6,
    "E_INTERNAL": 7,
}
