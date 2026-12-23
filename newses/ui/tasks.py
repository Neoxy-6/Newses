"""在背景執行緒做慢的事（連網、呼叫 AI、讀資料庫），做完回到畫面執行緒更新介面。"""
from __future__ import annotations

import traceback
from typing import Any, Callable

import shiboken6
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

_alive: set["_Job"] = set()


class _Job(QObject):
    done = Signal(object)
    failed = Signal(object)

    def __init__(self, fn: Callable[[], Any], on_done, on_fail, owner: QObject | None):
        super().__init__()
        self.fn, self.on_done, self.on_fail, self.owner = fn, on_done, on_fail, owner
        # 連到本物件（住在畫面執行緒）的方法 → Qt 會排隊到畫面執行緒執行
        self.done.connect(self._finish)
        self.failed.connect(self._fail)

    def _owner_ok(self) -> bool:
        return self.owner is None or shiboken6.isValid(self.owner)

    def _finish(self, result) -> None:
        _alive.discard(self)
        if self.on_done and self._owner_ok():
            self.on_done(result)

    def _fail(self, err) -> None:
        _alive.discard(self)
        if self._owner_ok():
            if self.on_fail:
                self.on_fail(err)
            else:
                traceback.print_exception(err)


class _Runner(QRunnable):
    def __init__(self, job: _Job):
        super().__init__()
        self.job = job

    def run(self) -> None:
        try:
            self.job.done.emit(self.job.fn())
        except Exception as e:  # noqa: BLE001 - 交給 on_fail 顯示
            self.job.failed.emit(e)


def run_bg(fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
           on_fail: Callable[[Exception], None] | None = None, owner: QObject | None = None) -> None:
    """fn 在背景執行；完成後在畫面執行緒呼叫 on_done(結果)。owner 被關掉後就不再回呼。"""
    job = _Job(fn, on_done, on_fail, owner)
    _alive.add(job)
    QThreadPool.globalInstance().start(_Runner(job))
