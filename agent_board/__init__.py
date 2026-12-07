"""AllHarness Gateway — Zero-dependency local multi-agent control plane & collaboration protocol."""

from .env_compat import VERSION as __version__

__all__ = ["Board", "get_board", "__version__"]


def __getattr__(name):
    # 延迟加载 store：安全边界等轻量子模块不能因 Board 依赖故障而不可用。
    if name in __all__:
        from .store import Board, get_board
        return {"Board": Board, "get_board": get_board}[name]
    raise AttributeError(name)
