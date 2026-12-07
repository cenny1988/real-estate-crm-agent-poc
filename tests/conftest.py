from __future__ import annotations

from pathlib import Path

import pytest

from spazicrm.config import Settings


@pytest.fixture()
def isolated_settings(tmp_path: Path) -> Settings:
    return Settings(
        app_mode="simulated",
        agent_topology="single",
        crm_db_path=tmp_path / "test_crm.db",
        memory_db_path=tmp_path / "test_memory.db",
        traces_log_path=tmp_path / "test_traces.jsonl",
        eval_report_path=tmp_path / "test_eval_report.json",
    )
