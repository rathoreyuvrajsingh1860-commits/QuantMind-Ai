import hashlib
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.evidence.schemas import EvidenceCreate
from src.evidence.url_sanitization import redact_source_url
from src.storage.models import Evidence


class EvidenceService:
    def __init__(self, session: Session):
        self.session = session

    def _generate_hash(self, content: str | None) -> str | None:
        if content is None:
            return None

        if not content.strip():
            raise ValueError("Evidence content cannot be empty or whitespace-only")

        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    def _redact_url(self, url: str | None) -> str | None:
        return redact_source_url(url)

    def _find_existing_evidence(
        self, source_id: UUID, content_hash: str
    ) -> Evidence | None:
        return self.session.execute(
            select(Evidence).where(
                Evidence.source_id == source_id,
                Evidence.content_hash == content_hash,
            )
        ).scalar_one_or_none()

    def create_evidence(self, data: EvidenceCreate) -> Evidence:
        content_hash = self._generate_hash(data.content)

        # Fast path: avoid an insert when evidence already exists.
        if data.source_id and content_hash:
            existing = self._find_existing_evidence(
                data.source_id, content_hash
            )
            if existing:
                return existing

        evidence = Evidence(
            source_id=data.source_id,
            document_id=data.document_id,
            publisher=data.publisher,
            title=data.title,
            source_url=self._redact_url(data.source_url),
            excerpt=data.excerpt,
            content_type=data.content_type,
            entity_id=data.entity_id,
            published_at=data.published_at,
            content_hash=content_hash,
            metadata_json=data.metadata_json,
            retrieved_at=datetime.now(UTC),
        )

        try:
            # Isolate the insert so a uniqueness conflict does not invalidate
            # the caller's outer transaction.
            with self.session.begin_nested():
                self.session.add(evidence)
                self.session.flush()
        except IntegrityError:
            # Another request may have inserted the same evidence after
            # our initial lookup. Recover only if that exact record exists.
            if data.source_id and content_hash:
                existing = self._find_existing_evidence(
                    data.source_id, content_hash
                )
                if existing:
                    return existing

            raise

        return evidence

    def get_evidence(self, evidence_id: UUID) -> Evidence | None:
        return self.session.get(Evidence, evidence_id)

    def get_evidence_by_entity(self, entity_id: UUID) -> list[Evidence]:
        return list(self.session.execute(
            select(Evidence).where(Evidence.entity_id == entity_id)
        ).scalars().all())

    def supersede_evidence(
        self,
        original_evidence_id: UUID,
        replacement_evidence_id: UUID,
    ) -> Evidence:
        """Link original evidence to its replacement without modifying its content."""
        if original_evidence_id == replacement_evidence_id:
            raise ValueError("Evidence cannot supersede itself")

        original = self.get_evidence(original_evidence_id)
        replacement = self.get_evidence(replacement_evidence_id)

        if original is None or replacement is None:
            raise ValueError("Original or replacement evidence was not found")

        if original.superseded_by_id is not None:
            raise ValueError("Evidence has already been superseded")

        # Ensure the replacement's existing chain cannot lead back to original
        # or contain a pre-existing cycle.
        current = replacement
        visited: set[UUID] = set()

        while current is not None:
            if current.id == original.id or current.id in visited:
                raise ValueError("Evidence supersession cycle detected")

            visited.add(current.id)

            if current.superseded_by_id is None:
                break

            current = self.get_evidence(current.superseded_by_id)
            if current is None:
                raise ValueError("Existing evidence supersession chain is broken")

        original.superseded_by_id = replacement.id
        self.session.flush()

        return original

    def resolve_evidence(self, evidence_id: UUID) -> Evidence | None:
        """Resolve evidence while detecting supersession cycles."""
        evidence = self.get_evidence(evidence_id)
        if evidence is None:
            return None

        visited: set[UUID] = set()

        while evidence.superseded_by_id is not None:
            if evidence.id in visited:
                raise ValueError("Evidence supersession cycle detected")

            visited.add(evidence.id)

            next_evidence = self.get_evidence(evidence.superseded_by_id)
            if next_evidence is None:
                break

            evidence = next_evidence

        if evidence.id in visited:
            raise ValueError("Evidence supersession cycle detected")

        return evidence
