from __future__ import annotations

from typing import TYPE_CHECKING

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, Qt, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..services.dataset_contracts import DatasetAttachmentInput
from ..services.project_workspace import ProjectWorkspaceService
from .analysis_search import AnalysisSearch, SearchEntry
from .app_menu import AppCommandHandlers, AppCommands
from .chat_workspace import ChatWorkspace, ConversationServices
from .chatbot import ThreadDetailView
from .conversation.execution import SubmissionExecutor
from .conversation_source_files import open_source_file
from .conversation.shortcuts import ConversationShortcuts
from .conversation_voice import VoiceServices
from .design import COLORS, GEOMETRY, apply_theme, style_button, style_text
from .history import HistoryPanel, HistoryPort
from .icons import icon
from .layout_debug import dump_layout_if_enabled
from .motion import PageStack
from .project_workspace import ProjectWorkspacePage
from .semantic_identity import identify
from .settings.contracts import SettingsTab
from .windows.auxiliary import AuxiliaryWindowCoordinator
from .workbench_inspector import WorkbenchInspector

if TYPE_CHECKING:
    from ..consumer_study import ResponseStudy


@dataclass(frozen=True, kw_only=True)
class WorkbenchWindows:
    inspector: Callable[[QWidget], WorkbenchInspector]
    auxiliary: Callable[[QWidget], AuxiliaryWindowCoordinator]


@dataclass(frozen=True)
class WorkbenchAccount:
    button: QPushButton
    admit_chat: Callable[[QWidget], bool]
    turn_finished: Callable[[], None] | None = None
    usage_tooltip: Callable[[str, QLabel], None] | None = None
    study: ResponseStudy | None = None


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
        conversation: ConversationServices,
        history_port: HistoryPort,
        project_workspace: ProjectWorkspaceService,
        windows: WorkbenchWindows,
        conversation_executor: SubmissionExecutor | None = None,
        shortcut_settings_path: Path | None = None,
        account: WorkbenchAccount | None = None,
        voice: VoiceServices | None = None,
    ) -> None:
        super().__init__()
        self._projects = project_workspace
        self._project_names: dict[int, str] = {}
        self._overview_project: int | None = None
        self._shortcut_settings_path = shortcut_settings_path
        self._auxiliary_windows = windows.auxiliary(self)
        self._auxiliary_windows.settings_saved.connect(self._reload_agent_provider)

        self._account_button = account.button if account is not None else None
        self._balance_refresh = account.turn_finished if account is not None else None
        self._find_button = QPushButton(parent=self)
        self._find_button.setIcon(icon("ph.magnifying-glass"))
        self._find_button.clicked.connect(self._find_analysis)
        identify(self._find_button, "workbench.search")

        self._history_panel = HistoryPanel(
            history_port,
            is_thread_running=lambda thread_id: (
                self._chat_workspace.thread_has_input_work(thread_id)
            ),
            parent=self,
        )
        self._thread_detail_view = ThreadDetailView(parent=self, fixed_model=None)
        if account:
            self._thread_detail_view.timeline.usage_tooltip = account.usage_tooltip
        self._project_page = ProjectWorkspacePage(project_workspace, self)
        self._inspector = windows.inspector(self)
        self._inspector.hide()
        self._inspector_width = 333
        self._chat_workspace = ChatWorkspace(
            services=conversation,
            history_panel=self._history_panel,
            thread_detail_view=self._thread_detail_view,
            conversation_executor=conversation_executor,
            study=account.study if account else None,
            admit_chat=(lambda: account.admit_chat(self)) if account else None,
            voice=voice,
            parent=self,
        )

        self._commands = AppCommands(self, AppCommandHandlers(
            settings=self._open_settings,
            about=self._auxiliary_windows.show_about,
            check_for_updates=self._auxiliary_windows.check_for_updates,
            new_analysis=self._chat_workspace.start_analysis,
            find=self._find_analysis,
        ))
        self._connect_feature_navigation()
        self.resize(1200, 780)
        self._setup_ui()
        self.retranslate_ui()
        self._chat_workspace.sync_model_options()
        self._reload_conversation_shortcuts()

    def _connect_feature_navigation(self) -> None:
        if self._chat_workspace.voice:
            self._chat_workspace.voice.setup_requested.connect(lambda: self._open_settings(tab=SettingsTab.VOICE))
        self._auxiliary_windows.interactive_answers_changed.connect(self._chat_workspace.refresh_interactive_answers)
        self._chat_workspace.conversation_changed.connect(self._sync_inspector_thread)
        self._chat_workspace.conversation_selected.connect(self._show_conversation)
        self._chat_workspace.artifact_preview_requested.connect(self._inspect_artifact)
        if self._balance_refresh is not None:
            self._chat_workspace.turn_finished.connect(self._balance_refresh)
        self._history_panel.projects_requested.connect(self._show_projects)
        self._history_panel.create_project_requested.connect(self._project_page.create_project)
        self._history_panel.create_project_for_thread_requested.connect(self._create_project_for_thread)
        self._history_panel.project_requested.connect(self._show_project)
        self._history_panel.project_analysis_requested.connect(self._chat_workspace.start_analysis)
        self._history_panel.threads_changed.connect(self._refresh_conversation_heading)
        self._history_panel.thread_project_changed.connect(self._refresh_project_overview)
        self._project_page.project_selected.connect(self._show_project)
        self._project_page.index_requested.connect(self._show_projects)
        self._project_page.conversation_requested.connect(self._chat_workspace.open_thread)
        self._project_page.analysis_requested.connect(self._chat_workspace.start_analysis)
        self._project_page.overview_requested.connect(self._toggle_inspector)
        self._project_page.data_requested.connect(self._inspect_dataset)
        self._thread_detail_view.composer.project_selected.connect(self._chat_workspace.choose_draft_project)
        self._thread_detail_view.composer.attachment_menu_opening.connect(self._check_attachable_data)
        self._thread_detail_view.composer.data_requested.connect(self._choose_data)
        self._inspector.close_requested.connect(self._close_inspector)
        self._inspector.open_file_requested.connect(self._chat_workspace.open_artifact)
        self._inspector.source_file_requested.connect(open_source_file)
        self._inspector.dataset_selected.connect(self._attach_data)
        self._inspector.task_requested.connect(self._show_background_task)
        self._inspector.task_results_requested.connect(self._show_task_results)
        self._inspector.thread_requested.connect(self._chat_workspace.open_thread)

    # Public delegations (Widget Lab and headed harness) ---------------------

    def refresh_hosted_models(self) -> None:
        self._chat_workspace.sync_model_options()

    def pause_hosted_chats(self) -> None:
        self._chat_workspace.pause_hosted_chats()

    @property
    def conversation_thread_id(self) -> int | None:
        return self._chat_workspace.conversation_thread_id

    @property
    def conversation_idle(self) -> bool:
        return self._chat_workspace.conversation_idle

    def refresh_history(self, *, selected_thread_id: int | None = None) -> None:
        self._chat_workspace.refresh_history(selected_thread_id=selected_thread_id)

    # Shell, layout, navigation ----------------------------------------------

    def _install_sidebar_actions(self) -> None:
        self._settings_button = QPushButton(parent=self)
        self._settings_button.setIcon(icon("ph.gear"))
        self._settings_button.clicked.connect(self._open_settings)
        self._knowledge_button = QPushButton(parent=self)
        self._knowledge_button.setIcon(icon("ph.books"))
        self._knowledge_button.clicked.connect(self._open_knowledge_workspace)
        self._tasks_button = QPushButton(parent=self)
        self._tasks_button.setIcon(icon("ph.clipboard-text"))
        self._tasks_button.setCheckable(True)
        self._tasks_button.clicked.connect(self._toggle_background_tasks)

        identify(self._settings_button, "main.header.settings")
        identify(self._knowledge_button, "main.header.knowledge")
        identify(self._tasks_button, "workbench.background-tasks")

        sidebar_rows = [self._knowledge_button, self._tasks_button, self._settings_button]
        if self._account_button is not None:
            sidebar_rows.append(self._account_button)
        for button in sidebar_rows:
            style_button(button, "row", align_left=True)
            button.setFixedHeight(GEOMETRY.control_height)
        # Search is a companion to "new analysis"; the shortcut lives in its tooltip.
        style_button(self._find_button, "secondary", compact=True)
        self._find_button.setFixedSize(GEOMETRY.control_height, GEOMETRY.control_height)
        footer = (self._account_button, self._settings_button) if self._account_button else (self._settings_button,)
        self._history_panel.install_navigation(
            search=self._find_button,
            destinations=(self._knowledge_button, self._tasks_button),
            footer=footer,
        )

    def _install_conversation_header(self, conversation: QWidget) -> None:
        self._inspect_button = QPushButton(self)
        self._inspect_button.setIcon(icon("ph.layout"))
        self._inspect_button.setCheckable(True)
        self._inspect_button.clicked.connect(self._toggle_inspector)
        style_button(self._inspect_button, "quiet", compact=True)
        identify(self._inspect_button, "workbench.inspect")
        self._conversation_title = QLabel(self)
        self._conversation_title.setTextFormat(Qt.TextFormat.PlainText)
        self._conversation_title.setMinimumWidth(0)
        self._conversation_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        style_text(self._conversation_title, "title")
        self._project_context = QPushButton(self)
        style_button(self._project_context, "quiet", compact=True, align_left=True, interaction_fill=False)
        # The project name starts on the title's left edge, so it gets no fill or side padding;
        # hover darkens the text instead.
        self._project_context.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                color: {COLORS.muted};
                border: 0;
                padding: 1px 0;
                text-align: left;
            }}
            QPushButton:hover {{ color: {COLORS.ink}; }}
            QPushButton:focus {{ color: {COLORS.ink}; text-decoration: underline; }}
        """)
        identify(self._project_context, "workbench.conversation.project")
        self._project_context.clicked.connect(self._back_to_project)
        heading = QHBoxLayout()
        heading.setContentsMargins(0, 0, 0, 0)
        labels = QVBoxLayout()
        labels.setSpacing(0)
        self._project_context.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        labels.addStretch(1)
        labels.addWidget(self._project_context)
        labels.addWidget(self._conversation_title)
        labels.addStretch(1)
        heading.addLayout(labels, 1)
        heading.addWidget(self._inspect_button)
        self._conversation_header = QWidget(conversation)
        self._conversation_header.setFixedHeight(60)
        self._conversation_header.setLayout(heading)
        identify(self._conversation_header, "workbench.conversation.header")

    def _setup_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("mainWindowRoot")
        apply_theme(root)
        layout = QVBoxLayout(root)
        layout.setObjectName("mainWindowRootLayout")
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        content_splitter = QSplitter(Qt.Orientation.Horizontal, root)
        content_splitter.setObjectName("workbenchSidebarSplitter")
        content_splitter.setChildrenCollapsible(False)
        content_splitter.setHandleWidth(5)
        self._install_sidebar_actions()
        content_splitter.addWidget(self._history_panel)
        self._splitter = QSplitter(Qt.Orientation.Horizontal, content_splitter)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setHandleWidth(3)
        self._workbench = PageStack(self._splitter)
        self._conversation_page = QWidget(self._workbench)
        work_area = QHBoxLayout(self._conversation_page)
        work_area.setContentsMargins(20, 0, 20, GEOMETRY.panel_padding)
        conversation = QWidget(self._conversation_page)
        conversation.setMaximumWidth(GEOMETRY.conversation_width)
        self._install_conversation_header(conversation)

        column = QVBoxLayout(conversation)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._conversation_header)
        column.addWidget(self._thread_detail_view, 1)
        work_area.addWidget(conversation, 1)
        self._workbench.addWidget(self._conversation_page)
        self._workbench.addWidget(self._project_page)
        if self._chat_workspace.voice:
            self._workbench.currentChanged.connect(self._chat_workspace.voice.leave)
        self._splitter.addWidget(self._workbench)
        self._splitter.addWidget(self._inspector)
        self._splitter.setStretchFactor(0, 1)
        self._splitter.setStretchFactor(1, 0)
        content_splitter.addWidget(self._splitter)
        content_splitter.setStretchFactor(0, 0)
        content_splitter.setStretchFactor(1, 1)
        self._sidebar_handle = content_splitter.handle(1)
        identify(self._sidebar_handle, "workbench.sidebar.resize")
        layout.addWidget(content_splitter, 1)

        self.setCentralWidget(root)
        content_splitter.setSizes([GEOMETRY.sidebar_width, self.width() - GEOMETRY.sidebar_width])
        self._search = AnalysisSearch(root, self._find_button, align=self._history_panel.new_button)
        self._search.entry_selected.connect(self._open_search_entry)
        self._refresh_projects()
        self._chat_workspace.refresh_history()
        # With no conversations yet this draft is Getting Started; signing in can wait until the first message.
        self._chat_workspace.start_analysis()
        dump_layout_if_enabled(root, reason="main-window-setup")

    def _show_projects(self) -> None:
        self._overview_project = None
        self._project_page.show_index()
        self._history_panel.set_projects_active(True)
        self._workbench.setCurrentWidget(self._project_page)
        self._close_inspector(restore_focus=False)
        self._inspector.set_context(thread_id=None, project_id=None)

    def _show_project(self, project_id: int) -> None:
        self._overview_project = project_id
        self._refresh_projects()
        self._project_page.show_project(project_id)
        self._history_panel.set_projects_active(True, project_id=project_id)
        self._workbench.setCurrentWidget(self._project_page)
        if self._inspector.mode != "workspace" or not self._project_page.can_open_inspector:
            self._close_inspector(restore_focus=False)
        self._inspector.set_context(thread_id=None, project_id=project_id)
        self._sync_inspector_buttons()

    def _show_conversation(self) -> None:
        self._overview_project = None
        self._history_panel.set_projects_active(False)
        self._workbench.setCurrentWidget(self._conversation_page)
        self._sync_inspector_thread(self._chat_workspace.conversation_thread_id)

    def _sync_inspector_thread(self, thread_id: int | None) -> None:
        if self._workbench.currentWidget() is self._conversation_page:
            if thread_id is None or self._inspector.mode != "workspace":
                self._close_inspector(restore_focus=False)
            self._inspector.set_context(thread_id=thread_id, project_id=self._chat_workspace.conversation_project_id)
            self._refresh_conversation_heading()
            self._sync_inspector_buttons()

    def _refresh_projects(self) -> None:
        self._project_names = {project.id: project.name for project in self._projects.list_projects()}
        self._history_panel.set_projects(self._project_names)

    def _create_project_for_thread(self, thread_id: int) -> None:
        project_id = self._project_page.ask_new_project()
        if project_id is None:
            return
        self._refresh_projects()
        self._history_panel.move_thread(thread_id, project_id)

    def _refresh_project_overview(self) -> None:
        if self._overview_project is not None:
            self._project_page.show_project(self._overview_project)
            if self._project_page.can_open_inspector:
                self._inspector.refresh_catalog()
            elif self._inspector.mode == "workspace":
                self._close_inspector(restore_focus=False)

    def _refresh_conversation_heading(self) -> None:
        if self._workbench.currentWidget() is not self._conversation_page:
            return
        project_id = self._chat_workspace.conversation_project_id
        thread_id = self._chat_workspace.conversation_thread_id
        self._conversation_header.setVisible(thread_id is not None)
        name = self._project_names.get(project_id) if project_id is not None else None
        self._project_context.setVisible(name is not None)
        if name is not None:
            self._project_context.setText(name.replace("&", "&&"))
            self._project_context.setAccessibleName(self.tr("Back to project %1").replace("%1", name))
        summary = next((thread for thread in self._history_panel.threads if thread.id == thread_id), None)
        title = self.tr("Untitled conversation")
        if summary is not None and summary.title:
            title = summary.title
        self._conversation_title.setText(title)
        self._conversation_title.setToolTip(title)
        self._thread_detail_view.composer.set_workspace_context(
            self._project_names, selected=project_id, draft=thread_id is None,
        )
        self._inspector.refresh_catalog()

    def _sync_inspector_buttons(self) -> None:
        opened = not self._inspector.isHidden()
        workspace = opened and self._inspector.mode == "workspace"
        is_conversation = self._workbench.currentWidget() is self._conversation_page
        self._inspect_button.setChecked(workspace and is_conversation)
        self._project_page.set_inspector_open(workspace and not is_conversation and self._overview_project is not None)
        self._tasks_button.setChecked(opened and self._inspector.mode == "background")

    def _show_inspector(self, opened: bool) -> None:
        if opened != self._inspector.isHidden():
            return
        if not opened:
            if self._inspector.isVisible():
                self._inspector_width = self._inspector.width()
            self._inspector.hide()
            return
        self._inspector.show()
        total = self._splitter.width() - self._splitter.handleWidth()
        self._splitter.setSizes([max(1, total - self._inspector_width), self._inspector_width])

    def _open_inspector(self) -> None:
        if self._inspector.isHidden():
            self._show_inspector(True)
            self._inspector.refresh(force=True)
        self._sync_inspector_buttons()

    def _toggle_inspector(self) -> None:
        if self._inspector.isVisible() and self._inspector.mode == "workspace":
            self._close_inspector()
            return
        if self._workbench.currentWidget() is self._conversation_page:
            self._sync_inspector_thread(self.conversation_thread_id)
        else:
            self._inspector.set_context(thread_id=None, project_id=self._overview_project)
        self._open_inspector()

    def _toggle_background_tasks(self) -> None:
        if self._inspector.isVisible() and self._inspector.mode == "background":
            self._close_inspector()
            return
        self._inspector.set_context(thread_id=None, project_id=None, mode="background")
        self._open_inspector()

    def _close_inspector(self, *, restore_focus: bool = True) -> None:
        mode = self._inspector.mode
        was_open = not self._inspector.isHidden()
        self._show_inspector(False)
        self._sync_inspector_buttons()
        if restore_focus and was_open:
            if mode == "background":
                opener: QWidget = self._tasks_button
            elif mode == "attach":
                opener = self._thread_detail_view.composer.attach_button
            elif self._workbench.currentWidget() is self._project_page:
                self._project_page.focus_inspector_action()
                return
            else:
                opener = self._inspect_button
            opener.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _choose_data(self) -> None:
        self._inspector.set_context(
            thread_id=self.conversation_thread_id, project_id=self._chat_workspace.conversation_project_id,
            mode="attach" if self.conversation_thread_id is None else "workspace",
        )
        self._open_inspector()
        self._inspector.show_data()

    def _check_attachable_data(self) -> None:
        self._thread_detail_view.composer.set_registered_data_available(self._inspector.has_attachable_data(
            thread_id=self.conversation_thread_id, project_id=self._chat_workspace.conversation_project_id,
        ))

    def _inspect_dataset(self, dataset_id: int) -> None:
        self._inspector.set_context(thread_id=None, project_id=self._overview_project)
        self._open_inspector()
        self._inspector.open_dataset(dataset_id)

    def _inspect_artifact(self, uri: str) -> None:
        self._sync_inspector_thread(self.conversation_thread_id)
        self._open_inspector()
        self._inspector.show_artifact(uri)

    def _attach_data(self, dataset: DatasetAttachmentInput) -> None:
        if self._workbench.currentWidget() is not self._conversation_page:
            self._chat_workspace.start_analysis(self._overview_project)
        self._chat_workspace.attach_dataset(dataset)
        if self.conversation_thread_id is None:
            self._close_inspector(restore_focus=False)
        self._thread_detail_view.composer.editor.setFocus()

    def _find_analysis(self) -> None:
        entries = [SearchEntry("project", key, name) for key, name in self._project_names.items()]
        entries.extend(
            SearchEntry(
                "thread", summary.id, summary.title or self.tr("Untitled conversation"),
                self._project_names.get(summary.project_id, "") if summary.project_id is not None else "",
            )
            for summary in self._history_panel.threads
        )
        self._search.reveal(entries)

    def _open_search_entry(self, kind: str, key: int) -> None:
        if kind == "project":
            self._show_project(key)
        else:
            self._chat_workspace.open_thread(key)

    def _back_to_project(self) -> None:
        project_id = self._chat_workspace.conversation_project_id
        if project_id is not None:
            self._show_project(project_id)

    def _open_settings(
        self,
        _checked: bool = False,
        *,
        tab: SettingsTab = SettingsTab.AI,
    ) -> None:
        self._auxiliary_windows.show_settings(tab=tab)

    def _open_knowledge_workspace(self) -> None:
        self._auxiliary_windows.show_knowledge()

    def _open_task_conversation(self, thread_id: int) -> bool:
        if self._workbench.currentWidget() is not self._conversation_page or self.conversation_thread_id != thread_id:
            self._chat_workspace.open_thread(thread_id)
        if self._workbench.currentWidget() is self._conversation_page and self.conversation_thread_id == thread_id:
            self._sync_inspector_thread(thread_id)
            return True
        return False

    def _show_task_results(self, task_id: int, thread_id: int) -> None:
        if self._open_task_conversation(thread_id):
            self._open_inspector()
            self._inspector.show_task_results(task_id)

    def _show_background_task(self, task_id: int, thread_id: int) -> None:
        if self._open_task_conversation(thread_id):
            self._open_inspector()
            self._inspector.show_task(task_id)

    def _reload_agent_provider(self) -> None:
        self._chat_workspace.sync_model_options()
        self._reload_conversation_shortcuts()

    def _reload_conversation_shortcuts(self) -> None:
        if self._shortcut_settings_path is not None:
            self._apply_shortcuts(ConversationShortcuts.load(self._shortcut_settings_path))
        else:
            self._apply_shortcuts(ConversationShortcuts())

    def _apply_shortcuts(self, shortcuts: ConversationShortcuts) -> None:
        self._thread_detail_view.composer.set_conversation_shortcuts(shortcuts)
        if self._chat_workspace.voice:
            self._chat_workspace.voice.set_shortcut(shortcuts.voice)

    # Lifecycle --------------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        super().closeEvent(event)
        if event.isAccepted():
            self._chat_workspace.shutdown()
            self._history_panel.shutdown()
            self._inspector.shutdown()
            self._auxiliary_windows.shutdown()
            self._commands.shutdown()
            self.closing.emit()

    def retranslate_ui(self) -> None:
        self.setWindowTitle(self.tr("Xenix"))
        self._commands.retranslate_ui()
        shortcut = self._commands.find.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
        self._find_button.setToolTip(f"{self.tr('Find analyses')} ({shortcut})")
        self._find_button.setAccessibleName(self.tr("Find analyses"))
        self._inspect_button.setText(self.tr("Data and results"))
        self._sidebar_handle.setAccessibleName(self.tr("Resize sidebar"))
        self._sidebar_handle.setToolTip(self._sidebar_handle.accessibleName())
        self._settings_button.setText(self.tr("Settings"))
        self._knowledge_button.setText(self.tr("Knowledge"))
        self._tasks_button.setText(QCoreApplication.translate("WorkbenchInspector", "Tasks"))
        self._tasks_button.setToolTip(QCoreApplication.translate("WorkbenchInspector", "Background tasks"))
        self._refresh_conversation_heading()
        self._history_panel.retranslate_ui()
        self._thread_detail_view.retranslate_ui()
        self._auxiliary_windows.retranslate_ui()
        self._chat_workspace.retranslate_ui()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)
