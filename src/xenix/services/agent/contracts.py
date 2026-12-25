"""对话入口与事件流。桌面逐步呈现，HTTP 同步等待，两者共享同一份会话历史。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar, Literal, Protocol

from sqlmodel import Field, SQLModel

from ..dataset_contracts import DatasetAttachmentInput
from ..llm.conversation_models import ConversationSnapshot, UserMessageReplacement
from .source_attachments import SourceAttachmentInput

if TYPE_CHECKING:
    from ..llm.service import LLMModelOption
    from ..storage.models import ConversationThreadRow
    from .chatbot_events import ChatbotEvent


class SubmitUserTurnInput(SQLModel):
    """已追加的提交在同一会话按 client_submission_id 去重，重试只返回快照。

    source_attachments 整批与消息一起登记。准备失败、准备时关闭流或追加被拒均不留副本，可重交原文件。
    提交成功后，编辑或删除消息不会删除数据。复用已登记的表请传 dataset_attachments。
    """

    thread_id: int | None = None
    text: str
    dataset_attachments: list[DatasetAttachmentInput] = Field(default_factory=list)
    source_attachments: list[SourceAttachmentInput] = Field(default_factory=list)
    fq_model_key: str | None = None
    interface_locale: str | None = None
    client_submission_id: str | None = None
    replacement: UserMessageReplacement | None = None


@dataclass(frozen=True)
class MessageDraftAttachment:
    name: str
    path: str | None
    dataset_ids: tuple[int, ...]


@dataclass(frozen=True)
class MessageDraft:
    """可复制用户或助手消息。following_ids 含全部后续已提交记录，排除正在采样的占位消息。"""

    text: str
    following_ids: tuple[int, ...]
    attachments: tuple[MessageDraftAttachment, ...]

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(item.path for item in self.attachments if item.path is not None))


class AttachmentImportStatus(StrEnum):
    """Transient source-materialization state for one Composer attachment."""

    PENDING = "pending"
    FAILED = "failed"


@dataclass(frozen=True)
class AttachmentImportProgress:
    """Path-free source-materialization state within the stream envelope."""

    source_index: int
    status: AttachmentImportStatus


@dataclass(frozen=True, kw_only=True)
class AttachmentImportEvent:
    """用户消息追加前的准备进度，按本次提交的源文件顺序定位附件。"""

    kind: ClassVar[Literal["attachment_import"]] = "attachment_import"
    is_final: ClassVar[Literal[False]] = False
    client_submission_id: str
    thread_id: int
    attachment_import: AttachmentImportProgress


@dataclass(frozen=True, kw_only=True)
class LiveChatEvent:
    """采样期间的临时反馈。下一份快照覆盖这次反馈。"""

    kind: Literal["thinking", "activity", "connection", "notice"]
    is_final: ClassVar[Literal[False]] = False
    client_submission_id: str
    thread_id: int
    pending_message_id: int
    chatbot_event: ChatbotEvent


@dataclass(frozen=True, kw_only=True)
class TurnSnapshot:
    """首次快照确认消息已追加。最终快照解除提交占用，停止后仍须接收。"""

    kind: ClassVar[Literal["snapshot"]] = "snapshot"
    client_submission_id: str
    snapshot: ConversationSnapshot
    chatbot_events: list[ChatbotEvent]
    pending_message_id: int | None = None
    is_final: bool = False

    @property
    def thread_id(self) -> int:
        return self.snapshot.thread.id


@dataclass(frozen=True, kw_only=True)
class TitleUpdated:
    """标题生成可晚于提交结束。只刷新历史，不能解锁后续提交。"""

    kind: ClassVar[Literal["title"]] = "title"
    is_final: ClassVar[Literal[True]] = True
    snapshot: ConversationSnapshot

    @property
    def thread_id(self) -> int:
        return self.snapshot.thread.id


type SubmissionEvent = AttachmentImportEvent | LiveChatEvent | TurnSnapshot
type AgentHarnessStreamEvent = SubmissionEvent | TitleUpdated


class ChatSession(Protocol):
    """创建、读取和修改单个会话。桌面的历史管理由 HistoryPort 提供。"""

    def create_thread(
        self,
        title: str | None = None,
        fq_model_key: str | None = None,
        interface_locale: str | None = None,
        *,
        project_id: int | None = None,
        onboarding: bool = False,
    ) -> ConversationSnapshot: ...

    def get_thread_snapshot(self, thread_id: int) -> ConversationSnapshot: ...
    def submit_user_turn_stream(
        self,
        input_data: SubmitUserTurnInput,
        *,
        should_steer: Callable[[], bool] | None = None,
    ) -> Iterator[AgentHarnessStreamEvent]:
        """追加前失败保留草稿，追加后失败重读历史。插队请求在完整交换之间生效。"""
        ...

    def pause_thread(self, thread_id: int) -> None:
        """阻止下一次采样，已开始的工具批次仍可完成。追加新的用户消息才会继续，重试旧提交不会解除暂停。"""
        ...

    def message_draft(self, thread_id: int, message_id: int) -> MessageDraft:
        """编辑只适用于用户消息。提交前重新读取草稿，确认截断范围后将 following_ids 交给 UserMessageReplacement。"""
        ...

    def set_thread_model(self, thread_id: int, fq_model_key: str) -> ConversationSnapshot: ...
    def project_chatbot_events(self, snapshot: ConversationSnapshot) -> list[ChatbotEvent]: ...


class ChatModels(Protocol):
    """供模型选择器读取。切换已创建会话的模型须通过 ChatSession。"""

    def model_options(self) -> list[LLMModelOption]: ...
    def default_fq_model_key(self) -> str: ...


class WorkspaceConversations(ChatSession, Protocol):
    """HTTP 入口另外提供历史列表和等待提交完成的同步接口。"""

    def list_threads(self) -> list[ConversationThreadRow]: ...
    def submit_user_turn(self, input_data: SubmitUserTurnInput) -> ConversationSnapshot: ...
