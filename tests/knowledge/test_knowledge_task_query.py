from datetime import timedelta

from sqlmodel import select

from xenix.services.knowledge_task_query import KnowledgeTaskQueryService
from xenix.services.knowledge_workspace_service import KnowledgeWorkspaceService
from xenix.services.storage.models import KnowledgeImportRow, KnowledgeIndexTaskRow, utc_now


def test_summary_keeps_refreshing_for_an_import_outside_recent_history(storage, monkeypatch) -> None:
    query = KnowledgeTaskQueryService(storage.session_factory)
    with storage.session_factory() as session:
        session.add(
            KnowledgeImportRow(
                original_file_name="older.txt",
                source_format="txt",
                status="running",
                updated_at=utc_now() - timedelta(days=1),
            )
        )
        session.add_all(
            KnowledgeImportRow(original_file_name=f"{i}.txt", source_format="txt", status="canonical_ready")
            for i in range(200)
        )
        session.commit()

    summary = query.summary()
    assert summary.recent_count == 200
    assert summary.active_count == 0
    assert summary.has_active_work
    workspace = KnowledgeWorkspaceService(
        knowledge_service=None, task_query=query, index_service=None, ocr_deployment=None
    )
    with monkeypatch.context() as checks:

        def reject_history(**kwargs):
            raise AssertionError("Workspace status loaded the task history")

        checks.setattr(query, "list_tasks", reject_history)
        assert workspace.load_status().has_active_work

    with storage.session_factory() as session:
        old = session.exec(select(KnowledgeImportRow).where(KnowledgeImportRow.status == "running")).one()
        old.status = "canonical_ready"
        session.add(old)
        session.add(KnowledgeIndexTaskRow(library_id="other", trigger="manual", status="queued"))
        session.commit()

    assert not query.summary().has_active_work
    assert query.has_active_work(library_id="other")
