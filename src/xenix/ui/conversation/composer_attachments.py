"""Ordered attachment state and chips belonging to one composer draft."""

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QWidget

from ..motion import reveal
from .presentation import ComposerAttachmentState, ComposerAttachmentStatus, SUPPORTED_DATASET_SUFFIXES
from .widgets import AttachmentChip


class ComposerAttachments(QWidget):
    files_attached = Signal(list)
    removed = Signal(str)
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._editable = True
        self._attachment_states: dict[str, ComposerAttachmentState] = {}
        self.setObjectName("chatAttachmentBar")
        self._attachment_layout = QHBoxLayout(self)
        self._attachment_layout.setObjectName("chatAttachmentLayout")
        self._attachment_layout.setContentsMargins(0, 0, 0, 0)
        self._attachment_layout.setSpacing(6)
        self._attachment_layout.addStretch(1)

        self.hide()

    def restore(self, states: tuple[ComposerAttachmentState, ...]) -> None:
        self._editable = True
        self._attachment_states = {state.path: state for state in states}
        self._refresh_attachment_chips()
        self.changed.emit()

    @property
    def paths(self) -> list[str]:
        return list(self._attachment_states)

    @property
    def states(self) -> dict[str, ComposerAttachmentState]:
        return self._attachment_states

    def prepare(self, attachment_paths: list[str]) -> None:
        for raw_path in attachment_paths:
            path = str(Path(raw_path).resolve())
            state = self._attachment_states.get(path)
            if state is not None:
                state.status = ComposerAttachmentStatus.PENDING
                state.error = None
        self._refresh_attachment_chips()

    def abort(self) -> None:
        for state in self._attachment_states.values():
            if state.status is ComposerAttachmentStatus.PENDING:
                state.status = ComposerAttachmentStatus.READY
                state.error = None
        self._refresh_attachment_chips()

    def add_local_files(self, paths: list[str], *, notify: bool = True) -> None:
        added_paths: list[str] = []
        for raw_path in paths:
            path = str(Path(raw_path).resolve())
            if Path(path).suffix.lower() not in SUPPORTED_DATASET_SUFFIXES:
                continue
            if path not in self._attachment_states:
                self._attachment_states[path] = ComposerAttachmentState(path=path)
                added_paths.append(path)
        self._refresh_attachment_chips()
        self.changed.emit()
        if notify and added_paths:
            self.files_attached.emit(added_paths)
            reveal(self)

    def set_attachment_status(
        self,
        path: str,
        status: ComposerAttachmentStatus,
        *,
        error: str | None = None,
    ) -> None:
        resolved_path = str(Path(path).resolve())
        state = self._attachment_states.get(resolved_path)
        if state is None:
            return
        state.status = status
        state.error = error
        self._refresh_attachment_chips()
        self.changed.emit()

    def _remove_attached_file(self, path: str) -> None:
        if not self._editable:
            return
        if path not in self._attachment_states:
            return
        self._attachment_states.pop(path)
        self._refresh_attachment_chips()
        self.changed.emit()
        self.removed.emit(path)

    def attach_dataset(self, key: str, title: str) -> None:
        if key in self._attachment_states:
            return
        self._attachment_states[key] = ComposerAttachmentState(
            path=key, label=title, status=ComposerAttachmentStatus.READY,
        )
        self._refresh_attachment_chips()
        self.changed.emit()


    def set_editable(self, enabled: bool) -> None:
        self._editable = enabled
        for index in range(self._attachment_layout.count()):
            item = self._attachment_layout.itemAt(index)
            widget = item.widget() if item is not None else None
            if isinstance(widget, AttachmentChip):
                widget.set_removal_enabled(enabled)

    def _refresh_attachment_chips(self) -> None:
        while self._attachment_layout.count() > 1:
            item = self._attachment_layout.takeAt(0)
            assert item is not None
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.setVisible(bool(self._attachment_states))
        for state in self._attachment_states.values():
            chip = AttachmentChip(state, self)
            chip.set_removal_enabled(self._editable)
            chip.remove_requested.connect(self._remove_attached_file)
            self._attachment_layout.insertWidget(self._attachment_layout.count() - 1, chip)

    def has_unready(self) -> bool:
        return any(
            state.status is not ComposerAttachmentStatus.READY
            for state in self._attachment_states.values()
        )

    def has_pending(self) -> bool:
        return any(
            state.status is ComposerAttachmentStatus.PENDING
            for state in self._attachment_states.values()
        )

    def ready_paths(self) -> list[str]:
        return [
            path for path, state in self._attachment_states.items()
            if state.status is ComposerAttachmentStatus.READY
        ]
