from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt, Signal
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..resources import package_resource_path
from ..services.agent import AgentHarnessService
from ..services.agent.source_attachments import DatasetAttachmentInput
from ..services.artifact_service import ArtifactService
from ..services.audit_service import AuditQueryService
from ..services.dataset_service import DatasetService
from ..services.link_router import LinkRouter
from ..services.llm import LLMService
from ..services.project_workspace import ProjectWorkspaceService
from .analysis_search import AnalysisSearch, SearchEntry
from .chat_workspace import ChatWorkspace
from .chatbot import ThreadDetailView
from .conversation.execution import SubmissionExecutor
from .conversation.shortcuts import ConversationShortcuts
from .design import COLORS, GEOMETRY, apply_theme, style_button, style_text
from .history import HistoryPanel, HistoryPort
from .icons import icon
from .inspector_slide import InspectorSlide
from .job_center import JobCenterView
from .layout_debug import dump_layout_if_enabled
from .motion import PageStack
from .project_workspace import ProjectWorkspacePage
from .semantic_identity import identify
from .settings.contracts import SettingsTab
from .windows.auxiliary import AuxiliaryWindowCoordinator
from .workbench_inspector import WorkbenchInspector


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
        project_workspace: ProjectWorkspaceService,
        audit: AuditQueryService,
        datasets: DatasetService,
        jobs_factory: Callable[[QWidget], JobCenterView],
        auxiliary_factory: Callable[[QWidget], AuxiliaryWindowCoordinator],
        conversation_executor: SubmissionExecutor | None = None,
        shortcut_settings_path: Path | None = None,
        open_account: Callable[[QWidget], None] | None = None,
        admit_chat: Callable[[QWidget], bool] | None = None,
    ) -> None:
        super().__init__()
        self._projects = project_workspace
        self._project_names: dict[int, str] = {}
        self._overview_project: int | None = None
        self._shortcut_settings_path = shortcut_settings_path
        self._auxiliary_windows = auxiliary_factory(self)
        self._auxiliary_windows.settings_saved.connect(self._reload_agent_provider)

        self._title_label = QLabel(parent=self)
        self._account_button: QPushButton | None = None
        if open_account is not None:
            self._account_button = QPushButton(parent=self)
            self._account_button.setIcon(icon("ph.user-circle"))
            self._account_button.clicked.connect(lambda: open_account(self))
            identify(self._account_button, "workbench.account")
        self._find_button = QPushButton(parent=self)
        self._find_button.setIcon(icon("ph.magnifying-glass"))
        self._find_button.clicked.connect(self._find_analysis)
        identify(self._find_button, "workbench.search")
        self._find_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._find_shortcut.activated.connect(self._find_analysis)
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

        self._history_panel = HistoryPanel(
            history_port,
            is_thread_running=lambda thread_id: (
                self._chat_workspace.thread_has_input_work(thread_id)
            ),
            parent=self,
        )
        self._thread_detail_view = ThreadDetailView(parent=self, fixed_model="Xenix AI" if open_account else None)
        self._project_page = ProjectWorkspacePage(project_workspace, self)
        self._inspector = WorkbenchInspector(audit, artifact_service, datasets, jobs_factory, self)
        self._inspector.hide()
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
        style_text(self._conversation_title, "heading")
        self._project_context = QPushButton(self)
        style_button(self._project_context, "quiet", compact=True, align_left=True)
        identify(self._project_context, "workbench.conversation.project")
        self._chat_workspace = ChatWorkspace(
            agent_harness_service=agent_harness_service,
            llm_service=llm_service,
            artifact_service=artifact_service,
            link_router=link_router,
            current_locale=current_locale,
            history_panel=self._history_panel,
            thread_detail_view=self._thread_detail_view,
            conversation_executor=conversation_executor,
            admit_chat=(lambda: admit_chat(self)) if admit_chat else None,
            parent=self,
        )

        self._chat_workspace.conversation_changed.connect(self._sync_inspector_thread)
        self._chat_workspace.conversation_selected.connect(self._show_conversation)
        self._chat_workspace.artifact_preview_requested.connect(self._inspect_artifact)
        self._history_panel.projects_requested.connect(self._show_projects)
        self._history_panel.create_project_requested.connect(self._project_page.create_project)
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
        self._project_context.clicked.connect(self._back_to_project)
        self._thread_detail_view.composer.project_selected.connect(self._chat_workspace.choose_draft_project)
        self._thread_detail_view.composer.attachment_menu_opening.connect(self._check_attachable_data)
        self._thread_detail_view.composer.data_requested.connect(self._choose_data)
        self._inspector.close_requested.connect(self._close_inspector)
        self._inspector.open_file_requested.connect(self._chat_workspace.open_artifact)
        self._inspector.source_file_requested.connect(self._chat_workspace.open_source_file)
        self._inspector.dataset_selected.connect(self._attach_data)
        self._inspector.task_requested.connect(self._show_background_task)
        self._inspector.task_results_requested.connect(self._show_task_results)
        self._inspector.thread_requested.connect(self._chat_workspace.open_thread)
        self._assign_semantic_identities()
        self.resize(1200, 780)
        self._setup_ui()
        self.retranslate_ui()
        self._chat_workspace.sync_model_options()
        self._reload_conversation_shortcuts()

    # Public delegations (Widget Lab and headed harness) ---------------------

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

    def _setup_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("mainWindowRoot")
        apply_theme(root)
        layout = QVBoxLayout(root)
        layout.setObjectName("mainWindowRootLayout")
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget(root)
        header.setObjectName("mainHeader")
        apply_theme(header, background=COLORS.chrome)
        header_layout = QGridLayout(header)
        header_layout.setObjectName("mainHeaderLayout")
        header_layout.setContentsMargins(
            GEOMETRY.panel_padding, 7, GEOMETRY.panel_padding, 7,
        )
        header_layout.setSpacing(GEOMETRY.control_gap)
        mark = QLabel(header)
        mark.setPixmap(QIcon(str(package_resource_path("app-icon.svg"))).pixmap(QSize(21, 21), self.devicePixelRatioF()))
        style_text(self._title_label, "wordmark")
        brand = QHBoxLayout()
        brand.addWidget(mark)
        brand.addWidget(self._title_label)
        brand.addStretch(1)
        header_layout.setColumnStretch(0, 1)
        header_layout.setColumnStretch(2, 1)
        style_button(self._find_button, "field", compact=True, align_left=True)
        self._find_button.setFixedSize(286, 31)
        header_layout.addLayout(brand, 0, 0)
        header_layout.addWidget(self._find_button, 0, 1)
        if self._account_button is not None:
            style_button(self._account_button, "quiet", compact=True)
            header_layout.addWidget(self._account_button, 0, 2, Qt.AlignmentFlag.AlignRight)
        layout.addWidget(header)

        content_splitter = QSplitter(Qt.Orientation.Horizontal, root)
        content_splitter.setObjectName("workbenchSidebarSplitter")
        content_splitter.setChildrenCollapsible(False)
        content_splitter.setHandleWidth(5)
        content_splitter.setStyleSheet(f"""
            QSplitter#workbenchSidebarSplitter::handle {{ background: {COLORS.sidebar}; }}
            QSplitter#workbenchSidebarSplitter::handle:hover,
            QSplitter#workbenchSidebarSplitter::handle:pressed {{ background: {COLORS.control_border}; }}
        """)
        utilities = QHBoxLayout()
        utilities.setSpacing(0)
        for button in (self._knowledge_button, self._tasks_button, self._settings_button):
            style_button(button, "quiet", compact=True, align_left=True)
            style_text(button, "caption")
            button.setIconSize(QSize(14, 14))
        utilities.addWidget(self._knowledge_button)
        utilities.addWidget(self._tasks_button)
        utilities.addWidget(self._settings_button)
        utilities.addStretch(1)
        sidebar_layout = self._history_panel.layout()
        assert isinstance(sidebar_layout, QVBoxLayout)
        sidebar_layout.addLayout(utilities)
        content_splitter.addWidget(self._history_panel)
        self._splitter = QSplitter(Qt.Orientation.Horizontal, content_splitter)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setHandleWidth(3)
        self._splitter.setStyleSheet(f"QSplitter::handle {{ background: {COLORS.subtle}; }}")
        self._workbench = PageStack(self._splitter)
        self._conversation_page = QWidget(self._workbench)
        work_area = QHBoxLayout(self._conversation_page)
        work_area.setContentsMargins(20, 0, 20, GEOMETRY.panel_padding)
        heading = QHBoxLayout()
        heading.setContentsMargins(0, 0, 0, 0)
        labels = QVBoxLayout()
        labels.setSpacing(0)
        self._project_context.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        labels.addWidget(self._project_context)
        labels.addWidget(self._conversation_title)
        heading.addLayout(labels, 1)
        heading.addWidget(self._inspect_button)
        conversation = QWidget(self._conversation_page)
        conversation.setMaximumWidth(GEOMETRY.conversation_width)
        self._conversation_header = QWidget(conversation)
        self._conversation_header.setFixedHeight(60)
        self._conversation_header.setLayout(heading)
        identify(self._conversation_header, "workbench.conversation.header")

        column = QVBoxLayout(conversation)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._conversation_header)
        column.addWidget(self._thread_detail_view, 1)
        work_area.addWidget(conversation, 1)
        self._workbench.addWidget(self._conversation_page)
        self._workbench.addWidget(self._project_page)
        self._splitter.addWidget(self._workbench)
        self._inspector_slide = InspectorSlide(self._splitter, self._inspector)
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
        self._search = AnalysisSearch(root, self._find_button)
        self._search.entry_selected.connect(self._open_search_entry)
        self._refresh_projects()
        self._chat_workspace.refresh_history()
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

    def _open_inspector(self) -> None:
        if self._inspector.isHidden():
            self._inspector_slide.set_open(True)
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
        self._inspector_slide.set_open(False)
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

    def _assign_semantic_identities(self) -> None:
        identify(self._settings_button, "main.header.settings")
        identify(self._knowledge_button, "main.header.knowledge")
        identify(self._tasks_button, "workbench.background-tasks")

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
            self._thread_detail_view.composer.set_conversation_shortcuts(
                ConversationShortcuts.load(self._shortcut_settings_path)
            )

    # Lifecycle --------------------------------------------------------------

    def closeEvent(self, event) -> None:  # type: ignore[override]
        super().closeEvent(event)
        if event.isAccepted():
            self._chat_workspace.shutdown()
            self._history_panel.shutdown()
            self._inspector.shutdown()
            self._auxiliary_windows.shutdown()
            self.closing.emit()

    def retranslate_ui(self) -> None:
        if self._account_button is not None:
            self.setWindowTitle(self.tr("Xenix"))
            self._account_button.setText(self.tr("Account"))
        else:
            self.setWindowTitle(self.tr("Xenix Native"))
        self._title_label.setText(self.tr("Xenix"))
        self._find_button.setText(f"{self.tr('Find analyses')}   Ctrl+K")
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
        if event.type() == QEvent.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)
