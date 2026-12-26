"""Exercise incremental selection across real, isolated pytest processes."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import run_pytest


@pytest.mark.slow
def test_affected_rediscovers_a_changed_fixture_without_python_edits(tmp_path: Path) -> None:
    script = tmp_path / "scripts" / "run_pytest.py"
    script.parent.mkdir()
    shutil.copyfile(run_pytest.__file__, script)
    fixture = tmp_path / "tests" / "fixtures" / "value.csv"
    fixture.parent.mkdir(parents=True)
    fixture.write_bytes(b"1")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "tests" / "test_reader.py").write_text(
        "from pathlib import Path\n"
        "def test_read_fixture():\n"
        "    Path('ran').touch()\n"
        "    assert Path('tests/fixtures/value.csv').read_bytes() == b'1'\n",
        encoding="utf-8",
    )

    def affected(*args: str, expected: int = 0) -> str:
        run = subprocess.run(
            [sys.executable, str(script), "-p", "testmon.pytest_testmon", "--testmon", "-q", *args],
            cwd=tmp_path, timeout=60, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=dict(os.environ, COVERAGE_CORE="ctrace", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                     PYTEST_ADDOPTS="", TESTMON_DATAFILE=str(tmp_path / ".testmondata")),
        )
        log = run.stdout.decode(errors="replace")
        assert run.returncode == expected, log
        return log

    ran = tmp_path / "ran"
    affected()
    ran.unlink()
    affected()
    assert not ran.exists()
    timestamp = fixture.stat()
    fixture.write_bytes(b"2")
    os.utime(fixture, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
    assert "test_read_fixture" in affected("--collect-only")
    assert not ran.exists()
    assert "test_read_fixture" in affected(expected=1)
    assert ran.is_file()
