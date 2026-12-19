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
