from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Column, ForeignKey, Index, Integer, UniqueConstraint, text
from sqlalchemy import Enum as SQLAlchemyEnum
from sqlmodel import Field, SQLModel

from .identity import identity_column
from .knowledge_rows import (
    KnowledgeCanonicalGenerationRow as KnowledgeCanonicalGenerationRow,
)
from .knowledge_rows import KnowledgeDerivationRow as KnowledgeDerivationRow
from .knowledge_rows import KnowledgeDocumentRow as KnowledgeDocumentRow
from .knowledge_rows import KnowledgeImportRow as KnowledgeImportRow
from .knowledge_rows import KnowledgeIndexTaskRow as KnowledgeIndexTaskRow
from .knowledge_rows import KnowledgeUnitRow as KnowledgeUnitRow
from .knowledge_rows import KnowledgeVectorGenerationRow as KnowledgeVectorGenerationRow
from .row_defaults import (
    DEFAULT_AGENT_INTERFACE_LOCALE as DEFAULT_AGENT_INTERFACE_LOCALE,
)
from .row_defaults import (
    DEFAULT_AGENT_THREAD_SYSTEM_PROMPT as DEFAULT_AGENT_THREAD_SYSTEM_PROMPT,
)
from .row_defaults import (
    default_agent_thread_system_prompt as default_agent_thread_system_prompt,
)
from .row_defaults import utc_now as utc_now


schema_metadata = SQLModel.metadata


class MLTaskType(StrEnum):
    FIT = "fit"
    HYPERPARAMETER_TUNING = "hyperparameter_tuning"
    EVALUATE = "evaluate"
    APPLY = "apply"


class MLTaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobDomain(StrEnum):
    KNOWLEDGE = "knowledge"
    ML = "ml"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DatasetSourceFormat(StrEnum):
    CSV = "csv"
    PARQUET = "parquet"
    XLSX = "xlsx"
    XLS = "xls"
    UNKNOWN = "unknown"


class ProblemKind(StrEnum):
    REGRESSION = "regression"
    CLASSIFICATION = "classification"
    CLUSTERING = "clustering"
    ANOMALY_DETECTION = "anomaly_detection"
    RECOMMENDATION = "recommendation"
    FORECASTING = "forecasting"
    TOPIC_MODELING = "topic_modeling"
    RETRIEVAL = "retrieval"


class MLTaskArtifactKind(StrEnum):
    MODEL = "model"
    HOLDOUT_DATA = "holdout_data"
    TRAINING_REPORT = "training_report"
    EVALUATION_REPORT = "evaluation_report"
    APPLY_RESULT = "apply_result"
    EXPORT_FILE = "export_file"
    OTHER = "other"


class ConversationMessageKind(StrEnum):
    USER = "user"
    CLIENT_CONTROL = "client_control"
    ASSISTANT = "assistant"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    PENDING_LLM_SAMPLING = "pending_llm_sampling"


class ConversationToolResultStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ArtifactKind(StrEnum):
    DATASET = "dataset"
    MODEL = "model"
    METRICS = "metrics"
    REPORT = "report"
    IMAGE = "image"
    PREDICTION = "prediction"
    FILE = "file"
    OTHER = "other"


class ProjectRow(SQLModel, table=True):
    __tablename__ = "project"

    id: int = Field(sa_column=identity_column(primary_key=True))
    name: str = Field(index=True)
    description: str | None = None
    is_workspace: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class DatasetRow(SQLModel, table=True):
    __tablename__ = "dataset"

    id: int = Field(sa_column=identity_column(primary_key=True))
    project_id: int = Field(foreign_key="project.id", index=True)
    name: str = Field(index=True)
    source_path: str
    source_format: DatasetSourceFormat = Field(default=DatasetSourceFormat.UNKNOWN, index=True)
    import_id: int | None = Field(default=None, foreign_key="dataset_import.id", index=True)
    workbook_id: int | None = Field(default=None, foreign_key="dataset_workbook.id", index=True)
    sheet_name: str | None = Field(default=None, index=True)
    sheet_index: int | None = Field(default=None, index=True)
    copied_from: int | None = Field(default=None, foreign_key="dataset.id", index=True)
    copied_at: datetime | None = None
    derived_from_dataset_id: int | None = Field(default=None, foreign_key="dataset.id", index=True)
    ml_task_id: int | None = Field(default=None, foreign_key="ml_task.id", index=True, unique=True)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class DatasetDerivationRow(SQLModel, table=True):
    """Authoritative operation record for one generated Dataset."""

    __tablename__ = "dataset_derivation"

    dataset_id: int = Field(primary_key=True, foreign_key="dataset.id")
    operation_name: str = Field(index=True)
    parameters_payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    agent_explanation: str | None = None
    origin_thread_id: int | None = Field(default=None, index=True)
    # Tool execution happens before the staged ToolCall Message is committed,
    # so this is a stable future reference rather than an immediate FK.
    tool_call_message_id: int | None = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=utc_now)


class DatasetDerivationInputRow(SQLModel, table=True):
    """One ordered input edge in a Dataset derivation."""

    __tablename__ = "dataset_derivation_input"
    __table_args__ = (
        UniqueConstraint(
            "derivation_dataset_id",
            "input_position",
            name="uq_dataset_derivation_input_position",
        ),
    )

    id: int = Field(sa_column=identity_column(primary_key=True))
    derivation_dataset_id: int = Field(foreign_key="dataset_derivation.dataset_id", index=True)
    input_dataset_id: int = Field(foreign_key="dataset.id", index=True)
    input_position: int
    alias: str | None = None


class DatasetImportRow(SQLModel, table=True):
    __tablename__ = "dataset_import"

    id: int = Field(sa_column=identity_column(primary_key=True))
    project_id: int = Field(foreign_key="project.id", index=True)
    original_path: str
    original_file_name: str
    source_format: DatasetSourceFormat = Field(default=DatasetSourceFormat.UNKNOWN, index=True)
    status: str = Field(default="succeeded", index=True)
    created_at: datetime = Field(default_factory=utc_now)


class DatasetWorkbookRow(SQLModel, table=True):
    __tablename__ = "dataset_workbook"

    id: int = Field(sa_column=identity_column(primary_key=True))
    import_id: int = Field(foreign_key="dataset_import.id", index=True)
    sheet_count: int = 0
    engine: str | None = None
    metadata_payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    created_at: datetime = Field(default_factory=utc_now)


class DatasetColumnBindingRow(SQLModel, table=True):
    __tablename__ = "dataset_column_binding"

    id: int = Field(sa_column=identity_column(primary_key=True))
    dataset_id: int = Field(foreign_key="dataset.id", index=True)
    role_bindings: list[dict[str, Any]] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    dataset_snapshot_payload: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    model_key: str | None = Field(default=None, index=True)
    model_family: str | None = Field(default=None, index=True)
    model_task_kind: str | None = Field(default=None, index=True)
    schema_version: int = Field(default=1)
    created_at: datetime = Field(default_factory=utc_now)


class MLTaskRow(SQLModel, table=True):
    __tablename__ = "ml_task"

    id: int = Field(sa_column=identity_column(primary_key=True))
    project_id: int = Field(foreign_key="project.id", index=True)
    origin_thread_id: int | None = Field(default=None, index=True)
    origin_tool_call_message_id: int | None = Field(default=None, index=True)
    agent_explanation: str | None = None
    submitted_parameters: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    dataset_id: int | None = Field(default=None, foreign_key="dataset.id", index=True)
    task_type: MLTaskType = Field(
        sa_column=Column(
            SQLAlchemyEnum(
                MLTaskType,
                values_callable=lambda enum_class: [member.value for member in enum_class],
            ),
            nullable=False,
            index=True,
        ),
    )
    status: MLTaskStatus = Field(
        sa_column=Column(
            SQLAlchemyEnum(
                MLTaskStatus,
                values_callable=lambda enum_class: [member.value for member in enum_class],
            ),
            nullable=False,
            index=True,
        ),
    )
    request_payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    result_payload: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    error_summary: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utc_now)


class JobRow(SQLModel, table=True):
    """Unified scheduling record owned by the Job layer."""

    __tablename__ = "job"
    __table_args__ = (UniqueConstraint("domain", "reference", name="uq_job_domain_reference"),)

    id: int = Field(sa_column=identity_column(primary_key=True))
    domain: JobDomain = Field(
        sa_column=Column(
            SQLAlchemyEnum(
                JobDomain,
                values_callable=lambda enum_class: [member.value for member in enum_class],
            ),
            nullable=False,
            index=True,
        ),
    )
    kind: str = Field(index=True)
    reference: int = Field(index=True)
    status: JobStatus = Field(
        sa_column=Column(
            SQLAlchemyEnum(
                JobStatus,
                values_callable=lambda enum_class: [member.value for member in enum_class],
            ),
            nullable=False,
            index=True,
        ),
    )
    phase: str = Field(default="queued")
    error_summary: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class MLTaskArtifactRow(SQLModel, table=True):
    __tablename__ = "ml_task_artifact"

    id: int = Field(sa_column=identity_column(primary_key=True))
    ml_task_id: int = Field(foreign_key="ml_task.id", index=True)
    artifact_kind: MLTaskArtifactKind = Field(
        sa_column=Column(
            SQLAlchemyEnum(
                MLTaskArtifactKind,
                values_callable=lambda enum_class: [member.value for member in enum_class],
            ),
            nullable=False,
            index=True,
        ),
    )
    absolute_path: str
    artifact_id: int | None = Field(default=None, foreign_key="artifact.id", index=True)
    ready_to_open: bool = True
    created_at: datetime = Field(default_factory=utc_now)


class ConversationThreadRow(SQLModel, table=True):
    __tablename__ = "conversation_thread"

    id: int = Field(sa_column=identity_column(primary_key=True))
    title: str | None = Field(default=None, index=True)
    project_id: int | None = Field(default=None, foreign_key="project.id", index=True)
    system_prompt: str = Field(default=DEFAULT_AGENT_THREAD_SYSTEM_PROMPT)
    selected_fq_model_key: str | None = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    # Sidebar arrangement only: pinned conversations lead the list, and a
    # dragged conversation keeps display_rank instead of following created_at.
    pinned_at: datetime | None = Field(default=None)
    display_rank: float | None = Field(default=None)
    # Sidebar marks: a turn finished out of view, and the latest turn failed.
    unread: bool = Field(default=False)
    last_turn_failed: bool = Field(default=False)


class ConversationMessageRow(SQLModel, table=True):
    """Conversation message row.

    Messages are append-only: once a row's kind leaves PENDING_LLM_SAMPLING it is
    immutable (enforced by the conversation_message_final_immutable trigger). The
    single PENDING_LLM_SAMPLING placeholder per thread (partial unique index
    ux_conversation_message_pending_thread) is the only row updated in place; the
    Conversation writer finalizes it together with its Tool Call/Result siblings.
    Callers must not mutate committed rows directly.
    """

    __tablename__ = "conversation_message"
    __table_args__ = (
        UniqueConstraint("thread_id", "sequence_index", name="uq_conversation_message_thread_sequence"),
        UniqueConstraint("thread_id", "client_submission_id", name="uq_conversation_message_client_submission"),
        UniqueConstraint("tool_call_message_id", name="uq_conversation_message_tool_result_call"),
        Index(
            "ux_conversation_message_pending_thread",
            "thread_id",
            unique=True,
            sqlite_where=text("kind = 'pending_llm_sampling'"),
        ),
    )

    id: int = Field(sa_column=identity_column(primary_key=True))
    thread_id: int = Field(foreign_key="conversation_thread.id", index=True)
    sequence_index: int = Field(index=True)
    kind: ConversationMessageKind = Field(
        sa_column=Column(
            SQLAlchemyEnum(
                ConversationMessageKind,
                values_callable=lambda enum_class: [member.value for member in enum_class],
            ),
            nullable=False,
            index=True,
        ),
    )
    client_submission_id: str | None = Field(default=None, index=True)
    content_payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    text: str | None = None
    reasoning: str | None = None
    refusal: str | None = None
    # Input plus output tokens reported for the model response that wrote this row.
    context_tokens: int | None = None
    provider_call_id: str | None = Field(default=None, index=True)
    tool_id: str | None = Field(default=None, index=True)
    contract_version: str | None = None
    arguments_payload: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    scope_fingerprint: str | None = None
    tool_call_message_id: int | None = Field(
        default=None,
        foreign_key="conversation_message.id",
        index=True,
    )
    result_status: ConversationToolResultStatus | None = Field(
        default=None,
        sa_column=Column(
            SQLAlchemyEnum(
                ConversationToolResultStatus,
                values_callable=lambda enum_class: [member.value for member in enum_class],
            ),
            nullable=True,
            index=True,
        ),
    )
    # Tool Results are direct JSON values.  A tabular result can therefore be
    # canonical Xenix Table Text (a string), while other Tools may return a
    # JSON object/array/scalar.  SQLite's existing JSON column already admits
    # every one of these values; this is a logical contract widening only.
    value_payload: Any | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    error_summary: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class ConversationCompactionRow(SQLModel, table=True):
    """A summary standing in for older Messages in provider requests.

    Messages from ``first_kept_message_id`` on are still sent verbatim;
    ``marker_message_id`` is where the timeline notes that it happened. Removing
    either Message, by editing history or deleting the Thread, removes the record.
    """

    __tablename__ = "conversation_compaction"

    id: int = Field(sa_column=identity_column(primary_key=True))
    thread_id: int = Field(foreign_key="conversation_thread.id", index=True)
    first_kept_message_id: int = Field(
        sa_column=Column(Integer, ForeignKey("conversation_message.id", ondelete="CASCADE"), nullable=False)
    )
    marker_message_id: int = Field(
        sa_column=Column(Integer, ForeignKey("conversation_message.id", ondelete="CASCADE"), nullable=False)
    )
    summary: str
    created_at: datetime = Field(default_factory=utc_now)


class ArtifactRow(SQLModel, table=True):
    __tablename__ = "artifact"

    id: int = Field(sa_column=identity_column(primary_key=True))
    kind: ArtifactKind = Field(default=ArtifactKind.OTHER, index=True)
    title: str = Field(index=True)
    absolute_path: str
    mime_type: str | None = Field(default=None, index=True)
    summary: str | None = None
    preview_payload: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    metadata_payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    ready_to_open: bool = True
    created_at: datetime = Field(default_factory=utc_now)


class ArtifactDerivationRow(SQLModel, table=True):
    __tablename__ = "artifact_derivation"

    artifact_id: int = Field(primary_key=True, foreign_key="artifact.id")
    origin_thread_id: int = Field(index=True)
    origin_tool_call_message_id: int | None = Field(default=None, index=True)
    payload: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))


class AuditExplanationRow(SQLModel, table=True):
    """Append-only Agent annotations; references never own their target's lifecycle."""

    __tablename__ = "audit_explanation"

    id: int = Field(sa_column=identity_column(primary_key=True))
    object_kind: str = Field(index=True)
    object_id: int = Field(index=True)
    thread_id: int = Field(index=True)
    tool_call_message_id: int | None = None
    text: str
    evidence: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utc_now)


class TrainedModelRow(SQLModel, table=True):
    __tablename__ = "trained_model"

    id: int = Field(sa_column=identity_column(primary_key=True))
    dataset_id: int | None = Field(default=None, foreign_key="dataset.id", index=True)
    ml_task_id: int = Field(foreign_key="ml_task.id", index=True, unique=True)
    model_key: str = Field(index=True)
    problem_kind: ProblemKind | None = Field(default=None, index=True)
    artifact_path: str
    metadata_payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @property
    def evaluation_task_id(self) -> int | None:
        """Follow-up evaluation linked during local publication, absent until scheduled."""
        key = self.metadata_payload.get("evaluation_ml_task_id")
        return key if type(key) is int else None
