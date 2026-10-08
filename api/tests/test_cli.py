"""S03 T5.1: the demo seed produces a usable, valid ward."""

from __future__ import annotations

from conftest import DBNAME, Api
from fastapi.testclient import TestClient

from nsched_api import cli
from nsched_api.db import connect_dicts


def test_seed_demo_creates_a_valid_ward(cluster, client: TestClient, owner) -> None:
    with connect_dicts(cluster.dsn("nsched_owner", DBNAME)) as conn:
        result = cli.seed_demo(conn, 30, "apn", seed=1)
    head = Api(client, result["head_nurse_token"])
    me = head.get("/me").json()
    assert me["role"] == "head_nurse" and me["wards"][0]["id"] == result["ward"]
    ward = result["ward"]
    staff = head.get(f"/wards/{ward}/staff").json()
    assert len(staff) == 30 and all(s["name"].startswith("合成") for s in staff)
    rule_set = head.get(f"/wards/{ward}/rule-set").json()
    assert rule_set["version"] == 1
    check = head.post(f"/wards/{ward}/rule-set/validate", {"rules": rule_set["rules"]}).json()
    assert check["errors"] == []
    nurse = Api(client, result["nurse_token"])
    assert nurse.get(f"/wards/{ward}/staff").status_code == 200
