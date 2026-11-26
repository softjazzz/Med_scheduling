"""S33 T6 (AC-08): 52-nurse (26+26) x 14-day fortnight split & weekly publish E2E test."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_verifier():
    path = (
        Path(__file__).resolve().parents[2] / "tools" / "dev" / "verify_s33_icu52_fortnight_e2e.py"
    )
    spec = importlib.util.spec_from_file_location("verify_s33_icu52_fortnight_e2e", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_s33_icu52_fortnight_e2e_full_chain() -> None:
    mod = _load_verifier()
    report = mod.run_s33_icu52_fortnight_e2e(time_limit_s=30)
    assert report["source_kind"] == "dev_synthetic_assumption"
    assert report["synthetic_dev_fixture"] is True
    assert report["scale"] == {
        "wards": 2,
        "staff_per_ward": 26,
        "total_staff": 52,
        "days": 14,
        "weeks": 2,
        "support_authorized_staff": 4,
    }
    assert report["joint_solve"]["split_mode"] == "fortnight_split"
    assert report["joint_solve"]["publishable"] is True
    assert len(report["weekly_versions"]) == 4
    assert all(report["assertions"].values()), report["assertions"]
