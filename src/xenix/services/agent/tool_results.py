"""业务工具的成功回执，输入见 tool_inputs，失败和超长回执见 AgentToolRegistry.invoke。

TableResult 的字符串是 XTT 原文，结构化回退见 DatasetReceipt 和 QueryTable。
"""

from typing import Any, Literal, Never, NotRequired, TypedDict

from ..analysis_graph.contracts import VegaLiteMetadata, WordCloudMetadata
from ..cleaning.reports import CleaningReport
from ..data_tokenization_contracts import TokenizationReport
from ..data_transform import DataQueryResult, SqlColumn, TransformReport
from ..knowledge_service import RetrievalMode


type TableResult[Payload] = str | Payload


class KnowledgeExcerpt(TypedDict):
    """只对外提供来源名称、有限摘录与可选位置，不暴露本地路径或内部标识。"""

    source: str
    excerpt: str
    location: NotRequired[str]


class KnowledgeLookupResult(TypedDict):
    """mode 是实际检索方式，空列表表示检索成功但无匹配。"""

    mode: RetrievalMode
    results: list[KnowledgeExcerpt]


type SkillResourceKind = Literal["references", "assets"]


class SkillGuidance(TypedDict):
    """读取说明和相对路径目录，不激活业务工具。"""

    skill_name: str
    instructions: str
    resources: dict[str, list[str]]


class SkillResource(TypedDict):
    """可直接按技能名和目录内路径读取，大小按 UTF-8 字节计。"""

    skill_name: str
    kind: SkillResourceKind
    path: str
    content: str
    size_bytes: int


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
    """data.clean、data.integrate、data.sample、data.tokenize 和 data.transform 的结果。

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
    synthetic: NotRequired[bool]


class QueryMatrix(TypedDict):
    """_schema 把列名映射为零基下标。第 i 行的字段 x 取 data[i][_schema[x]]。"""

    _schema: dict[str, int]
    data: list[list[object]]


class QueryTable(TypedDict):
    """data.query 的结构化回退。columns 每行依次是 name、type 和从零开始的 index。

    rows 使用返回的 name 和 index 寻址，保留空值和预览顺序。SQL 中的重名列由引擎消歧，
    调用方按 columns 中的实际名称读取，固定名称应显式指定唯一别名。截断时 total_row_count 仍表示完整行数。
    """

    columns: QueryMatrix
    rows: QueryMatrix
    returned_row_count: int
    total_row_count: int
    truncated: bool


def query_table(preview: DataQueryResult) -> QueryTable:
    """按服务返回的列顺序生成 XTT 与结构化回退共用的查询表。"""
    names = [column["name"] for column in preview.columns]
    return {
        "columns": {
            "_schema": {"name": 0, "type": 1, "index": 2},
            "data": [[column["name"], column["type"], index] for index, column in enumerate(preview.columns)],
        },
        "rows": {
            "_schema": {name: index for index, name in enumerate(names)},
            "data": [[row.get(name) for name in names] for row in preview.rows],
        },
        "returned_row_count": preview.returned_row_count,
        "total_row_count": preview.total_row_count,
        "truncated": preview.truncated,
    }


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


class CatalogModel(TypedDict):
    """单模型查询总是返回训练契约。按族查询可选详情，调参网格隐含详情。"""

    model_key: str
    display_name: str
    description: str
    problem_kind: str | None
    evaluation_kind: str
    model_family: str
    model_task_kind: str
    family: str
    recommendation_tier: int
    supports_fit: bool
    supports_evaluation: bool
    supports_apply: bool
    apply_mode: str
    supports_hyperparameter_tuning: bool
    summary_metric_name: NotRequired[str | None]
    requires_target: NotRequired[bool]
    train_role_schema: NotRequired[dict[str, object]]
    apply_role_schema: NotRequired[dict[str, object]]
    result_contract: NotRequired[dict[str, object]]
    param_schema: NotRequired[dict[str, object]]
    param_grid_schema: NotRequired[dict[str, object] | None]


class CatalogResult(TypedDict):
    model_keys: list[str]
    models: list[CatalogModel]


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
