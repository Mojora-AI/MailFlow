"""Global search endpoint.

Guarded by :data:`TenantCtx` rather than a single permission: the service gates
each entity type on its own permission, which is the only way one endpoint can
serve a reviewer and an auditor without leaking to either.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from mailflow.api.deps import SessionDep, TenantCtx
from mailflow.modules.search.schemas import SearchResponse
from mailflow.modules.search.service import MAX_LIMIT, SearchService

router = APIRouter(prefix="/search", tags=["search"])


@router.get("", response_model=SearchResponse)
async def global_search(
    session: SessionDep,
    context: TenantCtx,
    q: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 20,
) -> SearchResponse:
    return await SearchService(session, context).search(q, limit)
