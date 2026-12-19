from pathlib import Path

import pandas as pd

from xenix.services.ml.operations import _needs_legacy_arrow


def test_only_arrow_backed_evaluation_samples_need_the_component(tmp_path: Path) -> None:
    path = tmp_path / "holdout.pkl"
    for storage in ("python", "pyarrow"):
        with pd.option_context("mode.string_storage", storage):
            frame = pd.DataFrame({"label": ["销售", "pyarrow.lib"]})
        frame.to_pickle(path)
        assert _needs_legacy_arrow(path) is (storage == "pyarrow")
        pd.testing.assert_frame_equal(pd.read_pickle(path), frame)
