"""Global search schemas."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class SearchHitType(StrEnum):
    message = "message"
    document = "document"
    customer = "customer"
    project = "project"
    mailbox = "mailbox"


class SearchHit(BaseModel):
    """One result, already shaped for display.

    The server decides the title, the subtitle and the route. That keeps the
    frontend from having to know how a document is named or where a message
    lives, and it keeps the two from disagreeing.
    """

    type: SearchHitType
    id: str
    title: str
    subtitle: str | None = None
    detail: str | None = None
    #: An in-application path. Never an absolute URL - this value is handed
    #: straight to the router.
    path: str


class SearchResponse(BaseModel):
    query: str
    total: int
    #: Types the caller was not entitled to search, so the UI can say so instead
    #: of implying the tenant holds nothing of that kind.
    skipped_types: list[SearchHitType] = []
    results: list[SearchHit] = []
