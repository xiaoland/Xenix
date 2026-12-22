"""Task readers should not need to start the numerical engines."""

from pathlib import Path
import subprocess
import sys


def test_result_schemas_can_be_read_without_loading_model_engines() -> None:
    # Other tests import actual estimators during collection. Start with a clean module cache.
    probe = """
import sys
from xenix.services.ml.operations import OPERATIONS

# Spawn deserializes the operation before the optional Arrow runtime is mounted.
for operation in OPERATIONS:
    operation.request_type.model_json_schema()
    operation.result_type.model_json_schema()

engines = {"jieba", "numpy", "pandas", "pyarrow", "scipy", "sklearn"}
assert not engines.intersection(sys.modules), sorted(engines.intersection(sys.modules))
"""
    subprocess.run(
        [sys.executable, "-c", probe],
        cwd=Path(__file__).resolve().parents[2] / "src",
        check=True,
    )
