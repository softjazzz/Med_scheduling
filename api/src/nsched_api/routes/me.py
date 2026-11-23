"""Current user."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from nsched_api.auth import CurrentPrincipal, database
from nsched_api.db import Database
from nsched_api.domain.wards import ward_summaries

router = APIRouter(tags=["me"])


@router.get("/me")
def me(principal: CurrentPrincipal, db: Annotated[Database, Depends(database)]) -> dict[str, Any]:
    with db.tx_for_principal(principal) as conn:
        wards = ward_summaries(conn, sorted(principal.ward_ids))
    return {
        "user": {"id": str(principal.user_id), "display_name": principal.display_name},
        "role": principal.role,
        "wards": wards,
    }
