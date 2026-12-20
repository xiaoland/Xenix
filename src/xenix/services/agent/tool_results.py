"""业务工具的成功回执，输入见 tool_inputs，失败和超长回执见 AgentToolRegistry.invoke。

TableResult 的字符串是 XTT 原文，结构化回退见 DatasetReceipt 和 QueryTable。
"""

from typing import Any, Literal, Never, NotRequired, TypedDict

from ..analysis_graph.contracts import VegaLiteMetadata, WordCloudMetadata
from ..cleaning.reports import CleaningReport
from ..data_tokenization_contracts import TokenizationReport
from ..data_transform import SqlColumn, TransformReport


type TableResult[Payload] = str | Payload


class SkippedCleaning(TypedDict):
    """工具收到空计划时直接复用数据集，不打开源文件。未测量的行数以空值传递。"""

    row_count_before: None
    row_count_after: None
    rows_removed: Literal[0]
    operations: list[Never]
    validation_rules: list[Never]
    warnings: list[Never]
    no_op: Literal[True]


class DatasetReceipt(TypedDict):
    """data.clean、data.integrate、data.tokenize 和 data.transform 的结果。

    XTT 从开头的 tool 行起读取顶格元数据行，例如 dataset_id: 42 和 artifact_id: 73。
    只读首段，勿从预览表格或 source_dataset_id 提取输出编号。结构化回退用同名顶层键。
    dataset_id 交给后续工具，artifact_id 指向可打开的文件。空操作清洗复用原数据集，无文件。
    """

    dataset_id: int
    artifact_id: NotRequired[int]
    summary: NotRequired[str]
    inspection: NotRequired[dict[str, Any]]
    input_dataset_ids: NotRequired[list[int]]
    source_dataset_id: NotRequired[int]
    columns: NotRequired[list[SqlColumn]]
    row_count: NotRequired[int]
    row_count_before: NotRequired[int | None]
    row_count_after: NotRequired[int | None]
    scope: NotRequired[str]
    holdout_safe_model_preparation: NotRequired[bool]
    message: NotRequired[str]
    cleaning_report: NotRequired[CleaningReport | SkippedCleaning]
    tokenization_report: NotRequired[TokenizationReport]
    transform_report: NotRequired[TransformReport]


class QueryTable(TypedDict):
    """data.query 仅返回查询表格，无输出数据集或文件编号。"""

    columns: dict[str, Any]
    rows: dict[str, Any]
    returned_row_count: int
    total_row_count: int
    truncated: bool


class GraphResult(TypedDict):
    """analysis.graph 将图表登记为独立成果，dataset_id 指向输入。"""

    dataset_id: int
    artifact_id: int
    graph: VegaLiteMetadata | WordCloudMetadata


class FeatureSelection(TypedDict):
    """data.feature.select 保存的列角色，binding_id 用于训练。"""

    binding_id: int
    dataset_id: int
    role_bindings: list[dict[str, Any]]
    model_key: str | None
    model_family: str | None
    model_task_kind: str | None


class ArtifactLink(TypedDict):
    artifact_id: int
    kind: str
    uri: str


class TrainingArtifact(ArtifactLink):
    ml_task_id: int


class TrainingCandidate(TypedDict):
    """保留模型的稳定标识。各模型另附适用的指标，评估结果覆盖同名训练指标。"""

    trained_model_id: int
    model_key: str
    training_task_id: int
    evaluation_task_id: int | None


class TrainingResult(TypedDict):
    """训练和调参完成后按任务关联候选模型与文件。model.apply 接受 trained_model_id。"""

    dataset_id: int
    task_ids: list[int]
    trained_model_ids: list[int]
    models: list[TrainingCandidate]
    artifacts: list[TrainingArtifact]


class ApplyResult(TypedDict):
    """model.apply 完成后的文件和可选结果数据集。result 不含本地输出路径。"""

    ml_task_id: int
    artifact_id: int
    uri: str
    result_dataset_id: int | None
    result: dict[str, Any]


class TaskStatus(TypedDict):
    task_id: int
    status: str


class RunningTask(TaskStatus):
    logs: list[dict[str, Any]]


class PendingTasks(TypedDict):
    """训练、调参或应用等待超时，后台继续执行。用 task_ids 调用 model.task.query 或 model.task.stop。"""

    timed_out: Literal[True]
    task_ids: list[int]
    tasks: list[RunningTask]
    message: str


class TaskSnapshot(TaskStatus):
    task_type: str
    error_summary: str | None
    result: dict[str, Any]
    artifacts: list[ArtifactLink]
    details: NotRequired[dict[str, Any]]
    logs: NotRequired[list[dict[str, Any]]]


class TaskQueryResult(TypedDict):
    """task_ids 是请求的任务，tasks 还包含关联的训练和评估任务。"""

    task_ids: list[int]
    tasks: list[TaskSnapshot]


class TaskStopResult(TypedDict):
    """逐项返回请求取消后的状态，最终状态可再次查询。"""

    task_ids: list[int]
    tasks: list[TaskStatus]
