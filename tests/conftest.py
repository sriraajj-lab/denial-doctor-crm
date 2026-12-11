"""Isolate pytest runs from touching real workspace data/errors.csv."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_default_data_dir(tmp_path, monkeypatch):
    import src.common as common_mod

    isolated_data = tmp_path / "_isolated_data"
    isolated_data.mkdir(exist_ok=True)
    monkeypatch.setattr(common_mod, "DATA_DIR", isolated_data)

    orig_log_error = common_mod.log_error

    def _safe_log_error(stage, source, item_id, error_type, detail, path=None):
        return orig_log_error(stage, source, item_id, error_type, detail, path=path or (isolated_data / "errors.csv"))

    for mod_path in (
        "src.common",
        "src.adapters.adzuna",
        "src.adapters.jobspy_adapter",
        "src.adapters.reddit",
        "src.adapters.manual",
        "src.adapters.runner",
        "src.pipeline.gate",
        "src.pipeline.classify",
        "src.pipeline.resolve",
        "src.pipeline.contacts",
        "src.pipeline.verify",
        "src.pipeline.drafts",
    ):
        try:
            mod = __import__(mod_path, fromlist=["*"])
            if hasattr(mod, "DATA_DIR"):
                monkeypatch.setattr(mod, "DATA_DIR", isolated_data)
            if hasattr(mod, "log_error"):
                monkeypatch.setattr(mod, "log_error", _safe_log_error)
        except Exception:
            pass
