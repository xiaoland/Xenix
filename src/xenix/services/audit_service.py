"""Service-owned, read-only audit projection and separately owned Agent annotations."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timezone
from pathlib import Path
from typing import Annotated, Any

from pydantic import StringConstraints, TypeAdapter
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ..exceptions import NotFoundError, ValidationError
from .audit_contracts import (
    ArtifactDerivation,
    AuditDetail,
    AuditExplanation,
    AuditFile,
    AuditInput,
    AuditKind,
    AuditMembership,
    AuditReference,
    AuditScope,
    AuditSummary,
    CatalogScope,
    ProjectScope,
    ThreadScope,
)
from .storage.models import (
    ArtifactRow,
    AuditExplanationRow,
    DatasetRow,
    MLTaskRow,
    TrainedModelRow,
)
from .storage.repositories.audit import AuditCatalog, AuditRepository

ResultInterpretation = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]


def _require_record[Record](rows: dict[int, Record], reference: AuditReference) -> Record:
    record = rows.get(reference.id)
    if record is None:
        raise NotFoundError(f"Audit object '{reference.key}' was not found.")
    return record


class AuditQueryService:
    """从领域记录读取成果和来源。目录按范围筛选，详情可沿输入引用跨会话追溯。"""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self._repository = AuditRepository()

    def list_outputs(
        self,
        scope: AuditScope,
        *,
        category: str = "",
        search: str = "",
        limit: int = 50,
        task_id: int | None = None,
        offset: int = 0,
        membership: AuditMembership | None = None,
    ) -> list[AuditSummary]:
        """先按生成或引用关系归类，再筛选和分页。项目与全局目录只展示生成关系。"""
        if scope is CatalogScope.EMPTY:
            return []
        thread_id = scope.thread_id if isinstance(scope, ThreadScope) else None
        with self._session_factory() as session:
            catalog = self._repository.catalog(session, thread_id, details=False)

        summaries = []
        term = search.strip().casefold()
        for reference in self._outputs(catalog):
            summary = _summary(catalog, reference)
            if isinstance(scope, ProjectScope):
                thread = catalog.threads.get(summary.thread_id) if summary.thread_id is not None else None
                if thread is None or thread.project_id != scope.project_id:
                    continue
            elif isinstance(scope, ThreadScope) and summary.thread_id != scope.thread_id:
                if (reference.kind, reference.id) not in catalog.references and (
                    summary.task_id is None or ("task", summary.task_id) not in catalog.references
                ):
                    continue
                summary.membership = "referenced"
            if membership is not None and summary.membership != membership:
                continue
            if category and summary.category != category:
                continue
            if task_id is not None and summary.task_id != task_id:
                continue
            if term not in f"{summary.title} {reference.key}".casefold():
                continue
            summaries.append(summary)
        summaries.sort(key=lambda item: (item.created_at, item.reference.key), reverse=True)
        start = max(0, offset)
        return summaries[start : start + max(1, limit)]

    def _outputs(self, catalog: AuditCatalog) -> Iterator[AuditReference]:
        """数据和模型代表其已登记的文件，图表及报告仍单列。任务只作为证据出现。"""
        for dataset_id in catalog.datasets:
            yield AuditReference(kind="dataset", id=dataset_id)
        for model_id in catalog.models:
            yield AuditReference(kind="model", id=model_id)
        for artifact_id in catalog.artifacts:
            if not self._represented_file(catalog, artifact_id):
                yield AuditReference(kind="artifact", id=artifact_id)

    @staticmethod
    def _represented_file(catalog: AuditCatalog, artifact_id: int) -> bool:
        artifact = catalog.artifacts[artifact_id]
        if artifact.kind.value == "dataset" and artifact.metadata_payload.get("dataset_id") in catalog.datasets:
            return True
        for link in catalog.task_artifacts:
            if link.artifact_id == artifact_id:
                if artifact.kind.value == "model" and any(
                    model.ml_task_id == link.ml_task_id for model in catalog.models.values()
                ):
                    return True
                if any(dataset.ml_task_id == link.ml_task_id for dataset in catalog.datasets.values()) and (
                    artifact.kind.value in {"dataset", "prediction"}
                    or artifact.metadata_payload.get("ml_task_artifact_kind") == "export_file"
                ):
                    return True
        return False

    def get_detail(self, reference: AuditReference, *, thread_id: int | None = None) -> AuditDetail:
        """按对象身份读详情。thread_id 仅让该会话的解读优先，省略时优先展示生成会话的解读。"""
        with self._session_factory() as session:
            catalog = self._repository.catalog(session, thread_id)
            return _AuditDetailBuilder(catalog, reference).build(thread_id)


def _summary(catalog: AuditCatalog, reference: AuditReference) -> AuditSummary:
    kind, object_id = reference.kind, reference.id
    row: DatasetRow | TrainedModelRow | MLTaskRow | ArtifactRow
    task_id: int | None = None
    thread_id: int | None = None
    rationale = None
    category: str = kind
    if kind == "dataset":
        row = _require_record(catalog.datasets, reference)
        task_id = row.ml_task_id
        title = row.name
        derivation = catalog.derivations.get(object_id)
        if derivation:
            thread_id, rationale = derivation.origin_thread_id, derivation.agent_explanation
        if task_id and catalog.tasks[task_id].task_type.value == "apply":
            category = "application"
    elif kind == "model":
        row = _require_record(catalog.models, reference)
        task_id = row.ml_task_id
        title = row.metadata_payload.get("run_name") or row.metadata_payload.get("display_name") or row.model_key
    elif kind == "task":
        row = _require_record(catalog.tasks, reference)
        title, task_id = row.task_type.value, row.id
    else:
        row = _require_record(catalog.artifacts, reference)
        title = row.title
        category = (
            "chart"
            if row.kind.value == "image"
            else "report"
            if row.kind.value in {"report", "metrics"}
            else "artifact"
        )
        link = next((link for link in catalog.task_artifacts if link.artifact_id == object_id), None)
        task_id = link.ml_task_id if link else None
        file_derivation = catalog.artifact_derivations.get(object_id)
        if file_derivation:
            origin = ArtifactDerivation.model_validate(file_derivation.payload).origin
            thread_id, rationale = origin.thread_id, origin.explanation
    task = catalog.tasks.get(task_id) if task_id is not None else None
    if task:
        thread_id = thread_id or task.origin_thread_id
        rationale = rationale or task.agent_explanation
    thread = catalog.threads.get(thread_id) if thread_id is not None else None
    explanations = [item for item in catalog.explanations if item.object_kind == kind and item.object_id == object_id]
    return AuditSummary(
        reference=reference,
        title=title,
        category=category,
        created_at=row.created_at.replace(tzinfo=timezone.utc) if row.created_at.tzinfo is None else row.created_at,
        thread_id=thread_id,
        thread_title=thread.title if thread else None,
        thread_available=thread is not None,
        task_id=task_id,
        status=task.status.value if task else None,
        rationale=rationale,
        interpretation_available=bool(explanations),
    )


class _AuditDetailBuilder:
    """Collect inputs, evidence and files for one object from a consistent catalog snapshot."""

    def __init__(self, catalog: AuditCatalog, reference: AuditReference) -> None:
        self.catalog = catalog
        self.reference = reference
        self.detail = AuditDetail(summary=_summary(catalog, reference))
        self.file_ids: set[int] = set()

    def build(self, thread_id: int | None) -> AuditDetail:
        summary = self.detail.summary
        task = self.catalog.tasks.get(summary.task_id) if summary.task_id is not None else None
        if task:
            self._task_evidence(task)
        match self.reference.kind:
            case "dataset":
                self._dataset_evidence()
            case "model":
                self._model_evidence()
            case "artifact":
                self._artifact_evidence()
        self._resolve_files()
        self._attach_explanations(thread_id)
        return self.detail

    def add_input(self, kind: AuditKind, object_id: int | None, role: str = "") -> None:
        if not object_id:
            return
        ref = AuditReference(kind=kind, id=object_id)
        if ref == self.reference or any(item.reference == ref and item.role == role for item in self.detail.inputs):
            return
        try:
            title = _summary(self.catalog, ref).title
        except NotFoundError:
            title = ref.key
        self.detail.inputs.append(AuditInput(reference=ref, title=title, role=role))

    def _task_files(self, task_id: int) -> None:
        self.file_ids.update(
            link.artifact_id for link in self.catalog.task_artifacts if link.ml_task_id == task_id and link.artifact_id
        )

    def _task_evidence(self, task: MLTaskRow) -> None:
        self.detail.submitted_parameters = (
            self._public_record(task.submitted_parameters) if task.submitted_parameters is not None else None
        )
        self.detail.effective_parameters = self._public_record(task.request_payload)
        self.detail.evidence = self._public_record(task.result_payload or {})
        self.detail.evidence["task_status"] = task.status.value
        if task.error_summary:
            self.detail.evidence["error"] = task.error_summary
        self._task_files(task.id)
        if task.task_type.value == "apply":
            payload = task.result_payload or {}
            for source in payload.get("source_dataset_ids", []):
                self.add_input("dataset", source, "apply input")
            for source in payload.get("source_artifact_ids", []):
                self.add_input("artifact", source, "apply input")
            self.add_input("model", (task.request_payload.get("apply_model") or {}).get("trained_model_id"), "model")
        else:
            self.add_input("dataset", task.dataset_id, "training input")

    def _dataset_evidence(self) -> None:
        row = self.catalog.datasets[self.reference.id]
        derivation = self.catalog.derivations.get(row.id)
        if derivation:
            self.detail.submitted_parameters = derivation.parameters_payload
            self.detail.effective_parameters = None
            self.detail.evidence["operation"] = derivation.operation_name
            for edge in sorted(self.catalog.edges, key=lambda item: item.input_position):
                if edge.derivation_dataset_id == row.id:
                    self.add_input("dataset", edge.input_dataset_id, edge.alias or "input")
        elif row.import_id in self.catalog.imports:
            imported = self.catalog.imports[row.import_id]
            self.detail.evidence.update(source_file=imported.original_file_name, sheet=row.sheet_name)
        elif row.derived_from_dataset_id:
            self.add_input("dataset", row.derived_from_dataset_id, "recorded parent")
        self._dataset_reports(row.id)

    def _dataset_reports(self, dataset_id: int) -> None:
        for artifact in sorted(self.catalog.artifacts.values(), key=lambda item: item.id):
            if artifact.metadata_payload.get("dataset_id") == dataset_id and artifact.kind.value == "dataset":
                self.file_ids.add(artifact.id)
                for key in ("cleaning_report", "tokenization_report"):
                    if key in artifact.metadata_payload:
                        self.detail.evidence[key] = self._public_record(artifact.metadata_payload[key])

    def _model_evidence(self) -> None:
        model = self.catalog.models[self.reference.id]
        metadata = model.metadata_payload
        self.detail.selected_parameters = metadata.get("best_params") or None
        self.detail.evidence["model"] = self._public_record(metadata)
        evaluation_id = model.evaluation_task_id
        evaluation = self.catalog.tasks.get(evaluation_id) if evaluation_id is not None else None
        if evaluation:
            self.add_input("task", evaluation_id, "evaluation")
            self.detail.evidence["evaluation"] = self._public_record(evaluation.result_payload or {})
            self.detail.evidence["evaluation_status"] = evaluation.status.value
            self._task_files(evaluation.id)

    def _artifact_evidence(self) -> None:
        artifact = self.catalog.artifacts[self.reference.id]
        self.file_ids.add(artifact.id)
        file_derivation = self.catalog.artifact_derivations.get(artifact.id)
        if file_derivation:
            record = ArtifactDerivation.model_validate(file_derivation.payload)
            self.detail.submitted_parameters = record.origin.submitted_parameters
            self.detail.effective_parameters = record.effective_parameters
            for input_ref in record.inputs:
                self.add_input(input_ref.kind, input_ref.id)
        else:
            self.add_input("dataset", artifact.metadata_payload.get("dataset_id"))
        self.detail.evidence.update(self._public_record(artifact.metadata_payload))

    def _resolve_files(self) -> None:
        for object_id in sorted(self.file_ids):
            file = self.catalog.artifacts.get(object_id)
            if file:
                self.detail.files.append(
                    AuditFile(
                        artifact_id=object_id,
                        title=file.title,
                        available=file.ready_to_open and Path(file.absolute_path).is_file(),
                    )
                )

    def _attach_explanations(self, thread_id: int | None) -> None:
        explanations = [
            item
            for item in self.catalog.explanations
            if item.object_kind == self.reference.kind and item.object_id == self.reference.id
        ]
        preferred = thread_id or self.detail.summary.thread_id
        explanations.sort(key=lambda item: (item.thread_id == preferred, item.created_at, item.id), reverse=True)
        self.detail.explanations = [
            AuditExplanation(
                id=item.id,
                text=item.text,
                thread_id=item.thread_id,
                created_at=item.created_at.replace(tzinfo=timezone.utc)
                if item.created_at.tzinfo is None
                else item.created_at,
                evidence=[AuditReference.model_validate(ref) for ref in item.evidence],
            )
            for item in explanations
        ]

    @classmethod
    def _public_record(cls, payload: dict[str, Any]) -> dict[str, Any]:
        """Do not turn internal filesystem paths into UI link authorities."""

        def value(item: Any) -> Any:
            if isinstance(item, dict):
                return cls._public_record(item)
            if isinstance(item, list):
                return [value(child) for child in item]
            return item

        return {
            key: value(item)
            for key, item in payload.items()
            if not key.endswith(("_path", "_paths")) and key not in {"preview_rows", "input_rows"}
        }


class AuditExplanationService:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self._repository = AuditRepository()

    def explain(
        self,
        reference: AuditReference,
        *,
        text: str,
        evidence: list[AuditReference],
        thread_id: int,
        tool_call_message_id: int | None,
    ) -> int:
        text = TypeAdapter(ResultInterpretation).validate_python(text)
        if not evidence:
            raise ValidationError("An interpretation must reference its recorded evidence.")
        with self._session_factory() as session:
            catalog = self._repository.catalog(session, thread_id)
            if thread_id not in catalog.threads:
                raise NotFoundError("The authoring conversation no longer exists.")
            summary = _summary(catalog, reference)
            if (
                summary.thread_id != thread_id
                and (reference.kind, reference.id) not in catalog.references
                and ("task", summary.task_id) not in catalog.references
            ):
                raise ValidationError(f"'{reference.key}' is not associated with this conversation.")
            if summary.status in {"pending", "running"}:
                raise ValidationError("Wait for this task to finish before interpreting its result.")
            # A reused model grants access to its recorded supporting evidence, not
            # to unrelated objects that happen to share its original conversation.
            detail = _AuditDetailBuilder(catalog, reference).build(thread_id)
            allowed = {
                reference,
                *(item.reference for item in detail.inputs),
                *(AuditReference(kind="artifact", id=item.artifact_id) for item in detail.files),
            }
            if summary.task_id:
                allowed.add(AuditReference(kind="task", id=summary.task_id))
            for ref in evidence:
                item = _summary(catalog, ref)
                if ref not in allowed and item.thread_id != thread_id and (ref.kind, ref.id) not in catalog.references:
                    raise ValidationError(f"'{ref.key}' is not recorded supporting evidence for this conversation.")
            row = self._repository.append_explanation(
                session,
                AuditExplanationRow(
                    object_kind=reference.kind,
                    object_id=reference.id,
                    thread_id=thread_id,
                    tool_call_message_id=tool_call_message_id,
                    text=text,
                    evidence=[item.model_dump(mode="json") for item in evidence],
                ),
            )
            session.commit()
            return row.id
