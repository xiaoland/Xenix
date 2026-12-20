from unittest.mock import Mock, patch

import pytest

from xenix.services.ml.worker_pool import MLWorkerPool
from xenix.services.ml.worker_settings import (
    MLWorkerConfig,
    MLWorkerKind,
    MLWorkerSettings,
    MLWorkerSettingsService,
    MLWorkerSetupState,
    MLWorkerValidationStatus,
)


@patch("xenix.services.ml.worker_pool.SshMLWorkerRunner")
def test_dispatch_requires_validated_ssh_and_never_replays_remote_failure_locally(ssh, app_paths, tmp_path):
    settings = MLWorkerSettings()
    settings.pool.local_worker_enabled = False
    remote = MLWorkerConfig(
        id="remote", display_name="Remote", kind=MLWorkerKind.SSH, ssh_alias="example",
        setup_state=MLWorkerSetupState.READY,
    )
    settings.workers.append(remote)
    store = MLWorkerSettingsService(app_paths)
    store.save(settings)
    entrypoint = Mock()
    local = Mock()
    local.run.return_value = 0
    pool = MLWorkerPool(store, local_runner=local)
    with pytest.raises(RuntimeError, match="No ML workers"):
        pool.run(entrypoint, tmp_path)

    remote.last_validation.status = MLWorkerValidationStatus.SUCCEEDED
    settings.pool.local_worker_enabled = True
    store.save(settings)
    ssh.return_value.run.return_value = 1
    assert pool.run(entrypoint, tmp_path) == 1
    ssh.assert_called_once_with(remote)
    ssh.return_value.run.assert_called_once()
    local.run.assert_not_called()

    settings.pool.enabled = False
    settings.workers[0].enabled = False
    store.save(settings)
    assert pool.run(entrypoint, tmp_path) == 0
    local.run.assert_called_once()


def test_worker_protocol_round_trips_every_remote_command_and_spawn_target() -> None:
    import pickle

    from xenix.services.ml.operations import BY_TASK_TYPE, BY_WIRE_NAME, OPERATIONS
    from xenix.services.storage.models import MLTaskType

    assert set(BY_TASK_TYPE) == set(MLTaskType)
    assert len(BY_WIRE_NAME) == len(BY_TASK_TYPE) == len(OPERATIONS)
    for command in OPERATIONS:
        assert BY_TASK_TYPE[command.request_type.task_type] is BY_WIRE_NAME[command.wire_name]
        assert pickle.loads(pickle.dumps(command)) == command


def test_ssh_worker_never_uses_an_old_result_after_a_failed_download(tmp_path) -> None:
    import json

    from xenix.services.ml.execution import SshMLWorkerRunner
    from xenix.services.ml.operations import FIT

    directory = tmp_path / "321"
    directory.mkdir()
    (directory / "request.json").write_text('{"task_id":321}', encoding="utf-8")
    stale = directory / "result.json"
    stale.write_text('{"task_id":123}', encoding="utf-8")
    worker = MLWorkerConfig(
        id="remote", display_name="Remote", kind=MLWorkerKind.SSH, ssh_alias="host",
        remote_root="/tmp/example",
    )
    client = Mock()
    client.run.return_value.returncode = 0
    client.download.return_value = False
    runner = SshMLWorkerRunner(worker, client=client)
    assert runner.run(FIT, directory) == 1
    failure = json.loads(stale.read_bytes())
    assert failure["task_id"] == 321
    assert "result.json" in failure["error_summary"]


def test_apply_result_must_belong_to_the_task_being_published(tmp_path) -> None:
    from xenix.exceptions import ValidationError
    from xenix.services.ml.operations import APPLY

    result = tmp_path / "result.json"
    result.write_text(
        '{"task_id":16,"trained_model_id":8,"model_key":"m","output_file_path":"out.csv",'
        '"summary":{"row_count":4,"input_file_count":1}}', encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="received result"):
        APPLY.read_result(result, task_id=17)
    assert APPLY.read_result(result, task_id=16).summary.row_count == 4
