from unittest.mock import Mock

import pytest

from xenix import app
from xenix.config import get_app_paths
from xenix.trial_lock import TrialLockCheck, TrialLockReason, trial_lock_state_path


def test_expired_trial_only_blocks_self_hosted(tmp_path, monkeypatch):
    paths = get_app_paths(home=tmp_path)
    expired = TrialLockCheck(True, True, TrialLockReason.EXPIRED, trial_lock_state_path(paths))
    check = Mock(return_value=expired)
    monkeypatch.setattr(app, "check_trial_lock", check)
    startup = Mock()
    app._prepare_runtime(paths, startup, show=False, consumer=True)
    check.assert_not_called()
    startup.load_runtime.assert_called_once_with()
    startup.reset_mock()
    with pytest.raises(app.TrialLockStartupExit, match="expired"):
        app._prepare_runtime(paths, startup, show=False, consumer=False)
    check.assert_called_once_with(paths)
    startup.load_runtime.assert_not_called()
