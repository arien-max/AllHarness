"""FlowOps 任务板：网关挂载的「谁在改哪块」协作看板（不改文件、不锁文件）。"""

__all__ = ["Board", "get_board"]


def __getattr__(name):
    # 延迟加载 store：安全边界等轻量子模块不能因 Board 依赖故障而不可用。
    if name in __all__:
        from .store import Board, get_board
        return {"Board": Board, "get_board": get_board}[name]
    raise AttributeError(name)
