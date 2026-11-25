"""Ward templates (S03 AC-25)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import CurrentPrincipal, WriteScope
from nsched_api.db import Conn
from nsched_api.domain.config import load_shift_types
from nsched_api.domain.demo_seeds import DemoSeedId, apply_demo_seed, list_demo_seeds
from nsched_api.domain.rules import RuleEntry
from nsched_api.domain.templates import TEMPLATES
from nsched_api.domain.wards import bump_config_version, lock_config
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.routes.rule_sets import save_rule_set
from nsched_api.routes.shift_types import insert_shift_type

router = APIRouter(tags=["templates"])


class ApplyTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template: Literal["apn", "long_day_night", "apcn", "icu"]
    expected_version: int  # rule set version (0 for a new ward)


class ApplyDemoSeed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed_id: DemoSeedId
    code_only: bool = True
    expected_config_version: int = Field(default=0, ge=0)
    expected_rule_set_version: int = Field(default=0, ge=0)


@router.get("/ward-templates")
def list_templates(principal: CurrentPrincipal) -> list[dict[str, Any]]:
    return [
        {
            "id": key,
            "name": t["name"],
            "description": t["description"],
            "shift_types": t["shift_types"],
            "rules": t["rules"],
        }
        for key, t in TEMPLATES.items()
    ]


@router.post("/wards/{ward_id}/apply-template", status_code=201)
def apply_template(
    request: Request, scope: WriteScope, key: IdempotencyKey, body: ApplyTemplate
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        if load_shift_types(conn, scope.ward_id):
            raise ApiError(409, "WARD_NOT_EMPTY", "科室已有班种，不能再套用模板")
        template = TEMPLATES[body.template]
        for i, shift in enumerate(template["shift_types"]):
            insert_shift_type(conn, scope.tenant_id, scope.ward_id, {"sort_order": i * 10} | shift)
        bump_config_version(conn, scope.ward_id)
        entries = [RuleEntry.model_validate(e) for e in template["rules"]]
        version, warnings = save_rule_set(
            conn,
            request,
            scope,
            body.expected_version,
            entries,
            f"套用模板：{template['name']}",
            action="rule_set.apply_template",
            public_note=True,
        )
        audit.record(
            conn,
            request,
            scope,
            "ward.apply_template",
            "ward",
            str(scope.ward_id),
            {"template": body.template},
        )
        return 201, {
            "template": body.template,
            "shift_types": len(template["shift_types"]),
            "rule_set_version": version,
            "warnings": warnings,
        }

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/demo-seeds")
def get_demo_seeds(principal: CurrentPrincipal) -> list[dict[str, Any]]:
    return list_demo_seeds()


@router.post("/wards/{ward_id}/apply-demo-seed", status_code=201)
def post_apply_demo_seed(
    request: Request, scope: WriteScope, key: IdempotencyKey, body: ApplyDemoSeed
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 201, apply_demo_seed(
            conn,
            request,
            scope,
            seed_id=body.seed_id,
            code_only=body.code_only,
            expected_config_version=body.expected_config_version,
            expected_rule_set_version=body.expected_rule_set_version,
            persist_rules=lambda entries, note: save_rule_set(
                conn,
                request,
                scope,
                body.expected_rule_set_version,
                entries,
                note,
                action="rule_set.apply_demo_seed",
                public_note=True,
            ),
        )

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)
