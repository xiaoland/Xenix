from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..resources import package_resource_path
from ..services.agent import AgentHarnessService
from ..services.artifact_service import ArtifactService
from ..services.link_router import LinkRouter
from ..services.llm import LLMService
from .chat_workspace import ChatWorkspace
from .chatbot import ThreadDetailView
from .conversation.execution import SubmissionExecutor
from .conversation.shortcuts import ConversationShortcuts
from .design import GEOMETRY, apply_theme, style_button, style_text
from .history import HistoryPanel, HistoryPort
from .icons import icon
from .layout_debug import dump_layout_if_enabled
from .semantic_identity import identify
from .settings.contracts import SettingsTab
from .windows.auxiliary import AuxiliaryWindowCoordinator


class MainWindow(QMainWindow):
    """Application shell: window chrome, main-area layout, navigation, child lifecycle.

    Conversation orchestration lives in :class:`ChatWorkspace`; this window only
    constructs the child widgets, lays them out, and forwards top-level
    navigation.  That keeps ``HistoryPanel`` and ``ThreadDetailView`` buildable
    by the Widget Lab without instantiating the desktop service graph.
    """

    closing = Signal()

    def __init__(
        self,
        *,
        agent_harness_service: AgentHarnessService,
        llm_service: LLMService,
        artifact_service: ArtifactService,
        link_router: LinkRouter,
        current_locale: Callable[[], str],
        history_port: HistoryPort,
        auxiliary_factory: Callable[[QWidget], AuxiliaryWindowCoordinator],
        conversation_executor: SubmissionExecutor | None = None,
        shortcut_settings_path: Path | None = None,
    ) -> None:
        super().__init__()
        self._shortcut_settings_path = shortcut_settings_path
        self._auxiliary_windows = auxiliary_factory(self)
        self._auxiliary_windows.settings_saved.connect(self._reload_agent_provider)

        self._title_label = QLabel(parent=self)
        self._settings_button = QPushButton(parent=self)
        self._settings_button.setIcon(icon("ph.gear"))
        self._settings_button.clicked.connect(self._open_settings)
        self._knowledge_button = QPushButton(parent=self)
        self._knowledge_button.setIcon(icon("ph.books"))
        self._knowledge_button.clicked.connect(self._open_knowledge_workspace)
        self._jobs_button = QPushButton(parent=self)
        self._jobs_button.setIcon(icon("ph.clock"))
        self._jobs_button.clicked.connect(self._open_jobs)
        self._audit_button = QPushButton(parent=self)
        self._audit_button.setIcon(icon("ph.file-text"))
        self._audit_button.clicked.connect(self._open_audit_center)

        self._history_panel = HistoryPanel(
            history_port,
            is_thread_running=lambda thread_id: (
                self._chat_workspace.thread_has_input_work(thread_id)
            ),
            parent=self,
        )
        self._thread_detail_view = ThreadDetailView(parent=self)
        self._chat_workspace = ChatWorkspace(
            agent_harness_service=agent_harness_service,
            llm_service=llm_service,
            artifact_service=artifact_service,
            link_router=link_router,
            current_locale=current_locale,
            history_panel=self._history_panel,
            thread_detail_view=self._thread_detail_view,
            conversation_executor=conversation_executor,
            parent=self,
        )

        self._chat_workspace.conversation_changed.connect(self._auxiliary_windows.set_thread_id)
        self._auxiliary_windows.thread_requested.connect(self._chat_workspace.open_thread)
        self._auxiliary_windows.artifact_requested.connect(self._chat_workspace.open_artifact)
        self._assign_semantic_identities()
        self.resize(1080, 760)
        self._setup_ui()
        self.retranslate_ui()
        self._chat_workspace.sync_model_options()
        self._reload_conversation_shortcuts()

    # Public delegations (Widget Lab and headed harness) ---------------------

    @property
    def conversation_thread_id(self) -> int | None:
        return self._chat_workspace.conversation_thread_id

    @property
    def conversation_idle(self) -> bool:
        return self._chat_workspace.conversation_idle

    def refresh_history(self, *, selected_thread_id: int | None = None) -> None:
        self._chat_workspace.refresh_history(selected_thread_id=selected_thread_id)

    # Shell, layout, navigation ----------------------------------------------

    def _setup_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("mainWindowRoot")
        apply_theme(root)
        layout = QVBoxLayout(root)
        layout.setObjectName("mainWindowRootLayout")
        margin = GEOMETRY.window_padding
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(GEOMETRY.content_gap)

        header_layout = QHBoxLayout()
        header_layout.setObjectName("mainHeaderLayout")
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(12)
        mark = QLabel(root)
        mark.setPixmap(QIcon(str(package_resource_path("app-icon.svg"))).pixmap(QSize(24, 24), self.devicePixelRatioF()))
        style_text(self._title_label, "title")
        self._settings_button.setMinimumWidth(96)
        self._knowledge_button.setMinimumWidth(112)
        self._jobs_button.setMinimumWidth(72)
        self._audit_button.setMinimumWidth(88)
        for button in (self._jobs_button, self._audit_button, self._knowledge_button, self._settings_button):
            style_button(button, "quiet")
        header_layout.addWidget(mark)
        header_layout.addWidget(self._title_label)
        header_layout.addStretch(1)
        header_layout.addWidget(self._jobs_button)
        header_layout.addWidget(self._audit_button)
        header_layout.addWidget(self._knowledge_button)
        header_layout.addWidget(self._settings_button)
        layout.addLayout(header_layout)

        content_layout = QHBoxLayout()
        content_layout.setObjectName("mainContentLayout")
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(14)
        content_layout.addWidget(self._history_panel)
        content_layout.addWidget(self._thread_detail_view, 1)
        layout.addLayout(content_layout, 1)

        self.setCentralWidget(root)
        self._chat_workspace.open_initial_thread()
        dump_layout_if_enabled(root, reason="main-window-setup")

    def _assign_semantic_identities(self) -> None:
        identify(self._settings_button, "main.header.settings")
        identify(self._knowledge_button, "main.header.knowledge")
        identify(self._jobs_button, "main.header.jobs")
        identify(self._audit_button, "main.header.audit")

    def _open_settings(
        self,
        _checked: bool = False,
        *,
        tab: SettingsTab = SettingsTab.AI,
    ) -> None:
        self._auxiliary_windows.show_settings(tab=tab)

    def _open_knowledge_workspace(self) -> None:
        self._auxiliary_windows.show_knowledge()

    def _open_jobs(self) -> None:
        self._auxiliary_windows.show_jobs()

    def _open_audit_center(self) -> None:
        self._auxiliary_windows.show_audit()

    def _reload_agent_provider(self) -> None:
        self._chat_workspace.sync_model_options()
        self._reload_conversation_shortcuts()

    def _reload_conversation_shortcuts(self) -> None:
        if self._shortcut_settings_path is not None:
            self._thread_detail_view.composer.set_conversation_shortcuts(
                ConversationShortcuts.load(self._shortcut_settings_path)
            )

    # Lifecycle --------------------------------------------------------------

    def closeEvent(self, event) -> None:  # type: ignore[override]
        super().closeEvent(event)
        if event.isAccepted():
            self._chat_workspace.shutdown()
            self._history_panel.shutdown()
            self._auxiliary_windows.shutdown()
            self.closing.emit()

    def retranslate_ui(self) -> None:
        self.setWindowTitle(self.tr("Xenix Native"))
        self._title_label.setText(self.tr("Xenix"))
        self._settings_button.setText(self.tr("Settings"))
        self._knowledge_button.setText(self.tr("Knowledge"))
        self._jobs_button.setText(self.tr("Jobs"))
        self._audit_button.setText(self.tr("Audit Center"))
        self._history_panel.retranslate_ui()
        self._thread_detail_view.retranslate_ui()
        self._auxiliary_windows.retranslate_ui()
        self._chat_workspace.retranslate_ui()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)
