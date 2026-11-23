"""Current user."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from nsched_api.auth import CurrentPrincipal, database
from nsched_api.db import Database
from nsched_api.domain.pregnancy import load_self_restrictions
from nsched_api.domain.wards import ward_summaries

router = APIRouter(tags=["me"])


@router.get("/me")
def me(principal: CurrentPrincipal, db: Annotated[Database, Depends(database)]) -> dict[str, Any]:
    with db.tx_for_principal(principal) as conn:
        wards = ward_summaries(conn, sorted(principal.read_ward_ids))
    return {
        "user": {"id": str(principal.user_id), "display_name": principal.display_name},
        "role": principal.role,
        "staff_id": str(principal.staff_id) if principal.staff_id else None,
        "wards": wards,
        "scopes": {
            "read_ward_ids": sorted(str(x) for x in principal.read_ward_ids),
            "write_ward_ids": sorted(str(x) for x in principal.write_ward_ids),
            "read_department_ids": sorted(str(x) for x in principal.read_department_ids),
            "write_department_ids": sorted(str(x) for x in principal.write_department_ids),
            "read_campus_ids": sorted(str(x) for x in principal.read_campus_ids),
            "write_campus_ids": sorted(str(x) for x in principal.write_campus_ids),
            "cross_ward_copy_ward_ids": sorted(str(x) for x in principal.cross_ward_copy_ward_ids),
        },
    }


@router.get("/me/restrictions")
def my_restrictions(
    principal: CurrentPrincipal, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    """Self-service pregnancy/lactation restrictions bound to principal.staff_id (S27 AC-08)."""
    if principal.staff_id is None:
        return {"bound": False, "pregnancy_lactation": []}
    with db.tx_for_principal(principal) as conn:
        items = load_self_restrictions(conn, principal.staff_id)
    return {
        "bound": True,
        "staff_id": str(principal.staff_id),
        "pregnancy_lactation": items,
    }
