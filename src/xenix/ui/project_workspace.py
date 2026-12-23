"""Project index and the entry points for continuing an analysis."""

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..exceptions import ValidationError
from ..services.project_workspace import ProjectWorkspaceService
from .motion import PageStack
from .design import GEOMETRY, style_button, style_list, style_text
from .dialogs import prompt_text, show_message
from .icons import EDIT_OUTLINE_ICON, icon
from .semantic_identity import identify


class ProjectWorkspacePage(QWidget):
    project_selected = Signal(int)
    conversation_requested = Signal(int)
    analysis_requested = Signal(int)
    overview_requested = Signal()
    data_requested = Signal(int)
    index_requested = Signal()

    def __init__(self, service: ProjectWorkspaceService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._project_id: int | None = None
        self._latest_id: int | None = None

        self._pages = PageStack(self)
        self._index = QWidget(self._pages)
        self._detail = QWidget(self._pages)
        self._pages.addWidget(self._index)
        self._pages.addWidget(self._detail)
        self._index_title = QLabel()
        self._project_title = QLabel()
        for title in (self._index_title, self._project_title):
            title.setWordWrap(True)
            title.setTextFormat(Qt.TextFormat.PlainText)
            style_text(title, "title")
        self._create = QPushButton()
        self._back = QPushButton()
        self._back.setIcon(icon("ph.arrow-left"))
        self._start = QPushButton()
        self._start.setIcon(icon(EDIT_OUTLINE_ICON))
        self._continue = QPushButton()
        self._inspect = QPushButton()
        self._inspect.setCheckable(True)
        style_button(self._create, "primary")
        style_button(self._back, "quiet")
        style_button(self._start)
        style_button(self._continue, "primary")
        style_button(self._inspect, "quiet")
        self._create.clicked.connect(self.create_project)
        self._back.clicked.connect(self.index_requested)
        self._start.clicked.connect(self._start_analysis)
        self._continue.clicked.connect(self._continue_analysis)
        self._inspect.clicked.connect(self.overview_requested)

        self._project_list = QListWidget()
        self._conversation_list = QListWidget()
        self._dataset_list = QListWidget()
        for listing in (self._project_list, self._conversation_list, self._dataset_list):
            style_list(listing, transient_scrollbar=True)
            listing.setUniformItemSizes(True)
            listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for signal in (self._project_list.itemClicked, self._project_list.itemActivated):
            signal.connect(lambda item: self.project_selected.emit(item.data(Qt.ItemDataRole.UserRole)))
        for signal in (self._conversation_list.itemClicked, self._conversation_list.itemActivated):
            signal.connect(lambda item: self.conversation_requested.emit(item.data(Qt.ItemDataRole.UserRole)))
        for signal in (self._dataset_list.itemClicked, self._dataset_list.itemActivated):
            signal.connect(lambda item: self.data_requested.emit(item.data(Qt.ItemDataRole.UserRole)))

        self._no_projects = QLabel()
        self._no_conversations = QLabel()
        self._no_datasets = QLabel()
        self._conversations_title = QLabel()
        self._datasets_title = QLabel()
        for label in (self._no_projects, self._no_conversations, self._no_datasets):
            style_text(label, "caption")
            label.setWordWrap(True)
        for label in (self._conversations_title, self._datasets_title):
            style_text(label, "heading")

        self._build_project_index()
        self._build_project_detail()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._pages)
        identify(self._create, "workbench.project.create")
        identify(self._project_list, "workbench.project.list")
        identify(self._start, "workbench.project.new-analysis")
        identify(self._continue, "workbench.project.continue")
        identify(self._inspect, "workbench.project.inspect")
        identify(self._conversation_list, "workbench.project.conversations")
        identify(self._dataset_list, "workbench.project.datasets")
        self.retranslate_ui()

    def _build_project_index(self) -> None:
        index = self._layout(self._index)
        actions = QHBoxLayout()
        actions.addWidget(self._index_title, 1)
        actions.addWidget(self._create)
        index.addLayout(actions)
        index.addWidget(self._no_projects)
        index.addWidget(self._project_list, 1)
        index.addStretch(0)

    def _build_project_detail(self) -> None:
        detail = self._layout(self._detail)
        detail.addWidget(self._back, alignment=Qt.AlignmentFlag.AlignLeft)
        detail.addWidget(self._project_title)
        actions = QHBoxLayout()
        actions.addWidget(self._continue)
        actions.addWidget(self._start)
        actions.addStretch(1)
        actions.addWidget(self._inspect)
        detail.addLayout(actions)
        detail.addSpacing(GEOMETRY.panel_padding)
        sections = QHBoxLayout()
        sections.setSpacing(GEOMETRY.window_padding)
        for heading, empty, listing in (
            (self._conversations_title, self._no_conversations, self._conversation_list),
            (self._datasets_title, self._no_datasets, self._dataset_list),
        ):
            section = QVBoxLayout()
            section.addWidget(heading)
            section.addWidget(empty)
            section.addWidget(listing, 1)
            section.addStretch(0)
            sections.addLayout(section, 1)
        detail.addLayout(sections, 1)

    @staticmethod
    def _layout(parent: QWidget) -> QVBoxLayout:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(
            GEOMETRY.window_padding, GEOMETRY.window_padding,
            GEOMETRY.window_padding, GEOMETRY.window_padding,
        )
        layout.setSpacing(GEOMETRY.content_gap)
        return layout

    def show_index(self) -> None:
        projects = self._service.list_projects()
        self._project_id = None
        self._project_list.clear()
        for project in projects:
            self._add_item(self._project_list, project.name, project.id)
        self._project_list.setVisible(bool(projects))
        self._no_projects.setVisible(not projects)
        self._pages.setCurrentWidget(self._index)

    def set_inspector_open(self, opened: bool) -> None:
        self._inspect.setChecked(opened)

    @property
    def can_open_inspector(self) -> bool:
        return not self._inspect.isHidden()

    def focus_inspector_action(self) -> None:
        self._inspect.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def show_project(self, project_id: int) -> None:
        overview = self._service.overview(project_id)
        self._project_id = project_id
        self._project_title.setText(overview.project.name)
        self._conversation_list.clear()
        for thread in overview.conversations:
            self._add_item(
                self._conversation_list, thread.title or self.tr("Untitled conversation"), thread.id,
            )
        self._dataset_list.clear()
        for dataset in overview.datasets:
            self._add_item(self._dataset_list, dataset.name, dataset.id)
        has_conversations = bool(overview.conversations)
        self._inspect.setVisible(has_conversations or bool(overview.datasets))
        self._latest_id = overview.conversations[0].id if has_conversations else None
        self._continue.setVisible(has_conversations)
        style_button(self._start, "secondary" if has_conversations else "primary")
        self._conversation_list.setVisible(has_conversations)
        self._no_conversations.setVisible(not has_conversations)
        self._dataset_list.setVisible(bool(overview.datasets))
        self._no_datasets.setVisible(not overview.datasets)
        self._pages.setCurrentWidget(self._detail)

    @staticmethod
    def _add_item(listing: QListWidget, name: str, item_id: int) -> None:
        item = QListWidgetItem(name)
        item.setSizeHint(QSize(0, GEOMETRY.control_height))
        item.setData(Qt.ItemDataRole.UserRole, item_id)
        item.setToolTip(name)
        listing.addItem(item)

    def create_project(self) -> None:
        project_id = self.ask_new_project()
        if project_id is not None:
            self.project_selected.emit(project_id)

    def ask_new_project(self) -> int | None:
        """Ask for a name and create the project; None when cancelled or left blank."""
        name, accepted = prompt_text(self, self.tr("New project"), self.tr("Project name"))
        if not accepted:
            return None
        try:
            project = self._service.create_project(name)
        except ValidationError:
            show_message("warning", self, self.tr("New project"), self.tr("Enter a project name."))
            return None
        return project.id

    def _start_analysis(self) -> None:
        if self._project_id is not None:
            self.analysis_requested.emit(self._project_id)

    def _continue_analysis(self) -> None:
        if self._latest_id is not None:
            self.conversation_requested.emit(self._latest_id)

    def retranslate_ui(self) -> None:
        self._index_title.setText(self.tr("Projects"))
        self._create.setText(self.tr("New project"))
        self._back.setText(self.tr("All projects"))
        self._start.setText(self.tr("New analysis"))
        self._continue.setText(self.tr("Continue analysis"))
        self._inspect.setText(self.tr("Data and results"))
        self._conversations_title.setText(self.tr("Conversations"))
        self._datasets_title.setText(self.tr("Data"))
        self._no_projects.setText(self.tr("Create a project to keep its conversations and data together."))
        self._no_conversations.setText(self.tr("No analyses yet. Start a new analysis to get going."))
        self._no_datasets.setText(self.tr("Data imported in project conversations will appear here."))

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
            if self._project_id is not None and self.isVisible():
                self.show_project(self._project_id)
        super().changeEvent(event)
