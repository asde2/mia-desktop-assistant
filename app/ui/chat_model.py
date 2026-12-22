"""List model backing the text chat window."""
from __future__ import annotations

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, Qt, Signal, Slot


class ChatModel(QAbstractListModel):
    RoleRole = Qt.UserRole + 1
    TextRole = Qt.UserRole + 2

    countChanged = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._rows: list[dict] = []

    # ---- Qt model plumbing ------------------------------------------------
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        if role == self.RoleRole:
            return row["role"]
        if role == self.TextRole:
            return row["text"]
        return None

    def roleNames(self) -> dict:  # noqa: N802
        return {self.RoleRole: b"role", self.TextRole: b"text"}

    @Property(int, notify=countChanged)
    def count(self) -> int:
        return len(self._rows)

    # ---- mutations (gui thread only) -------------------------------------
    def add(self, role: str, text: str) -> int:
        self.beginInsertRows(QModelIndex(), len(self._rows), len(self._rows))
        self._rows.append({"role": role, "text": text})
        self.endInsertRows()
        self.countChanged.emit()
        return len(self._rows) - 1

    def append_to_last(self, delta: str, role: str = "assistant") -> None:
        if not self._rows or self._rows[-1]["role"] != role:
            self.add(role, delta)
            return
        self._rows[-1]["text"] += delta
        idx = self.index(len(self._rows) - 1, 0)
        self.dataChanged.emit(idx, idx, [self.TextRole])

    def set_last(self, text: str, role: str = "assistant") -> None:
        if not self._rows or self._rows[-1]["role"] != role:
            self.add(role, text)
            return
        self._rows[-1]["text"] = text
        idx = self.index(len(self._rows) - 1, 0)
        self.dataChanged.emit(idx, idx, [self.TextRole])

    def clear(self) -> None:
        self.beginResetModel()
        self._rows.clear()
        self.endResetModel()
        self.countChanged.emit()

    @Slot()
    def reset_chat(self) -> None:
        self.clear()
