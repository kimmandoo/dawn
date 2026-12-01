"""Bounded dispatch: the visible waiting order stays editable until a slot opens."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import threading
import time

from PySide6.QtCore import QMimeData, QModelIndex, QThread, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QFrame, QListWidget

from .downloader import DownloadJob, run_job
from .theme import ACCENT


class Worker(QThread):
    progressed = Signal(int, dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cv = threading.Condition()
        self._pending = OrderedDict()
        self._cancels = {}
        self._parallel = 2
        self._running = 0
        self._paused = self._stopping = False

    @property
    def max_parallel(self):
        with self._cv:
            return self._parallel

    @max_parallel.setter
    def max_parallel(self, value):
        with self._cv:
            self._parallel = value
            self._cv.notify()

    def add(self, job_id: int, job: DownloadJob):
        with self._cv:
            event = threading.Event()
            self._cancels[job_id] = event
            self._pending[job_id] = (job, event)
            self._cv.notify()

    def set_paused(self, paused: bool):
        with self._cv:
            self._paused = paused
            self._cv.notify()

    def pending_ids(self):
        with self._cv:
            return tuple(self._pending)

    def move_pending(self, ids, anchor=None, *, after=False):
        """Move still-waiting IDs together; None means next. Stale targets are no-ops."""
        with self._cv:
            pending = self._pending
            chosen = [jid for jid in ids if jid in pending]
            if chosen and (anchor is None or (anchor in pending and anchor not in chosen)):
                if anchor is None:
                    for jid in reversed(chosen):
                        pending.move_to_end(jid, last=False)
                else:
                    moved = [(jid, pending.pop(jid)) for jid in chosen]
                    ordered = OrderedDict()
                    for jid, entry in pending.items():
                        if jid == anchor and not after:
                            ordered.update(moved)
                        ordered[jid] = entry
                        if jid == anchor and after:
                            ordered.update(moved)
                    self._pending = ordered
            return tuple(self._pending)

    def cancel(self, job_id: int):
        with self._cv:
            ev = self._cancels.get(job_id)
            if ev is None:
                return
            ev.set()
            waiting = self._pending.pop(job_id, None) is not None
            if waiting:
                del self._cancels[job_id]
        if waiting:
            self.progressed.emit(job_id, {"event": "cancelled"})

    def stop(self):
        with self._cv:
            self._stopping = True
            for event in self._cancels.values():
                event.set()
            self._pending.clear()
            self._cancels.clear()
            self._cv.notify()

    def run(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            while True:
                with self._cv:
                    while not self._stopping and (self._paused or not self._pending or self._running >= self._parallel):
                        self._cv.wait()
                    if self._stopping:
                        return
                    jid, (job, event) = self._pending.popitem(last=False)
                    self._running += 1
                pool.submit(self._run_one, jid, job, event)

    def _run_one(self, jid, job, event):
        last_emit = 0.

        def emit(data):
            nonlocal last_emit
            if data.get('event') == 'progress' and data.get('phase') != 'postprocess':
                now = time.monotonic()
                if (data.get('fraction') or 0.) < 1. and now - last_emit < .08:
                    return
                last_emit = now
            self.progressed.emit(jid, data)

        try:
            if event.is_set():
                emit({'event': 'cancelled'})
            else:
                run_job(job, emit, event)
        finally:
            with self._cv:
                if self._cancels.get(jid) is event:  # A retry may already own the ID.
                    del self._cancels[jid]
                self._running -= 1
                self._cv.notify()


class JobQueueList(QListWidget):
    _MIME = 'application/x-dawn-waiting-jobs'

    def __init__(self, worker, parent=None):
        super().__init__(parent)
        self.worker = worker
        self.allow_reorder = True
        self.setDragDropMode(QListWidget.InternalMove)
        self._drag_ids = ()
        self._line = QFrame(self.viewport())
        self._line.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._line.setStyleSheet(f'background: {ACCENT};')
        self._line.hide()

    def _selected_pending(self):
        selected = {item.data(Qt.UserRole) for item in self.selectedItems() if not item.isHidden()}
        return tuple(jid for jid in self.worker.pending_ids() if jid in selected) if selected else ()

    def selected_pending_count(self):
        return len(self._selected_pending())

    def prioritize_selected(self):
        self.sync_pending_order(self.worker.move_pending(self._selected_pending()))

    def sync_pending_order(self, order=None):
        if order is None:
            order = self.worker.pending_ids()
        if len(order) < 2:
            return
        waiting = set(order)
        items = [self.item(i) for i in range(self.count())]
        by_id = {item.data(Qt.UserRole): item for item in items}
        ordered = iter(order)
        root = QModelIndex()
        for i, item in enumerate(items):
            target = by_id[next(ordered)] if item.data(Qt.UserRole) in waiting else item
            if self.item(i) is not target:
                # Model moves preserve persistent indexes, embedded row widgets and selection.
                self.model().moveRow(root, self.row(target), root, i)

    def startDrag(self, supported):
        if not self.allow_reorder:
            return
        self._drag_ids = self._selected_pending()
        if self._drag_ids:
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData(self._MIME, b'1')
            drag.setMimeData(mime)
            drag.exec(Qt.MoveAction)
            self._drag_ids = ()
            self._line.hide()

    def _internal(self, event):
        return self.allow_reorder and event.source() is self and self._drag_ids and event.mimeData().hasFormat(self._MIME)

    def dragEnterEvent(self, event):
        if self._internal(event):
            event.setDropAction(Qt.MoveAction)
            event.accept()
        else:
            event.ignore()  # External links belong to the parent window.

    def _target(self, pos):
        item = self.itemAt(pos)
        if item is None:
            return None
        jid = item.data(Qt.UserRole)
        if jid in self._drag_ids or jid not in self.worker.pending_ids():
            return None
        rect = self.visualItemRect(item)
        after = pos.y() >= rect.center().y()
        return jid, after, rect.bottom() - 1 if after else rect.top()

    def dragMoveEvent(self, event):
        pos = event.position().toPoint()
        target = self._target(pos) if self._internal(event) else None
        if target is None:
            self._line.hide()
            event.ignore()
            return
        self._line.setGeometry(3, target[2], self.viewport().width() - 6, 2)
        self._line.raise_()
        self._line.show()
        event.setDropAction(Qt.MoveAction)
        event.accept()
        bar = self.verticalScrollBar()
        if pos.y() < 16 or pos.y() > self.viewport().height() - 16:
            bar.setValue(bar.value() + (-1 if pos.y() < 16 else 1) * bar.singleStep())

    def dragLeaveEvent(self, event):
        self._line.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._line.hide()
        target = self._target(event.position().toPoint()) if self._internal(event) else None
        if target is None:
            event.ignore()
            return
        self.sync_pending_order(self.worker.move_pending(self._drag_ids, target[0], after=target[1]))
        event.setDropAction(Qt.MoveAction)
        event.accept()
