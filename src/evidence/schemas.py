from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class EvidenceCreate(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source_id: UUID | None = None
    document_id: UUID | None = None
    publisher: str | None = None
    title: str | None = None
    source_url: str | None = None
    excerpt: str | None = None
    content_type: str | None = None
    entity_id: UUID | None = None
    published_at: datetime | None = None
    content: str | None = None
    metadata_json: dict = Field(default_factory=dict)

class EvidenceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    source_id: UUID | None
    document_id: UUID | None
    publisher: str | None
    title: str | None
    source_url: str | None
    excerpt: str | None
    content_type: str | None
    entity_id: UUID | None
    superseded_by_id: UUID | None
    published_at: datetime | None
    retrieved_at: datetime
    content_hash: str | None
    metadata_json: dict
