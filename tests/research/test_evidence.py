from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.evidence.schemas import EvidenceCreate
from src.evidence.service import EvidenceService
from src.storage.models import Base, DataSource, Evidence


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    yield session
    session.close()

@pytest.fixture
def evidence_service(session):
    return EvidenceService(session)

def test_create_evidence_deduplication(session, evidence_service):
    # Setup source
    source = DataSource(name="AlphaVantage", source_type="api", provider="alpha_vantage")
    session.add(source)
    session.commit()

    content = "Revenue for Q3 was 100M"
    data1 = EvidenceCreate(
        source_id=source.id,
        content=content,
        publisher="AlphaVantage",
        source_url="https://api.example.com/data?apikey=secret123"
    )

    e1 = evidence_service.create_evidence(data1)
    session.commit()

    data2 = EvidenceCreate(
        source_id=source.id,
        content=content,
        publisher="AlphaVantage",
        source_url="https://api.example.com/data?apikey=otherkey"
    )

    e2 = evidence_service.create_evidence(data2)
    session.commit()

    assert e1.id == e2.id
    assert e1.content_hash == e2.content_hash
    assert "apikey=" in e1.source_url
    assert "secret123" not in e1.source_url

def test_redact_url(evidence_service):
    url = "https://www.alphavantage.co/query?function=OVERVIEW&symbol=IBM&apikey=demo"
    redacted = evidence_service._redact_url(url)
    assert "apikey=" in redacted
    assert "demo" not in redacted
    assert "symbol=IBM" in redacted

def test_resolve_evidence_supersession(session, evidence_service):
    e1 = Evidence(title="V1", content_hash="h1", retrieved_at=datetime.now(UTC))
    session.add(e1)
    session.flush()

    e2 = Evidence(title="V2", content_hash="h2", retrieved_at=datetime.now(UTC))
    session.add(e2)
    session.flush()

    e1.superseded_by_id = e2.id
    session.commit()

    resolved = evidence_service.resolve_evidence(e1.id)
    assert resolved.id == e2.id
    assert resolved.title == "V2"

def test_resolve_evidence_cycle_protection(session, evidence_service):
    e1 = Evidence(title="V1", content_hash="h1", retrieved_at=datetime.now(UTC))
    session.add(e1)
    session.flush()

    e1.superseded_by_id = e1.id
    session.commit()

    with pytest.raises(ValueError, match="Evidence supersession cycle detected"):
        evidence_service.resolve_evidence(e1.id)

def test_resolve_evidence_multi_node_cycle_protection(session, evidence_service):
    e1 = Evidence(title="V1", content_hash="h1", retrieved_at=datetime.now(UTC))
    e2 = Evidence(title="V2", content_hash="h2", retrieved_at=datetime.now(UTC))
    e3 = Evidence(title="V3", content_hash="h3", retrieved_at=datetime.now(UTC))

    session.add_all([e1, e2, e3])
    session.flush()

    e1.superseded_by_id = e2.id
    e2.superseded_by_id = e3.id
    e3.superseded_by_id = e1.id
    session.commit()

    with pytest.raises(ValueError, match="Evidence supersession cycle detected"):
        evidence_service.resolve_evidence(e1.id)

def test_resolve_evidence_multi_step_supersession(session, evidence_service):
    e1 = Evidence(title="V1", content_hash="h1", retrieved_at=datetime.now(UTC))
    e2 = Evidence(title="V2", content_hash="h2", retrieved_at=datetime.now(UTC))
    e3 = Evidence(title="V3", content_hash="h3", retrieved_at=datetime.now(UTC))

    session.add_all([e1, e2, e3])
    session.flush()

    e1.superseded_by_id = e2.id
    e2.superseded_by_id = e3.id
    session.commit()

    resolved = evidence_service.resolve_evidence(e1.id)

    assert resolved.id == e3.id
    assert resolved.title == "V3"

def test_redact_multiple_sensitive_query_parameters(evidence_service):
    url = (
        "https://api.example.com/data"
        "?symbol=IBM&api_key=abc123&access_token=tok456"
        "&client_secret=sec789&x-api-key=key999"
        "&function=OVERVIEW"
    )

    redacted = evidence_service._redact_url(url)
    params = dict(__import__("urllib.parse", fromlist=["parse_qsl"]).parse_qsl(
        __import__("urllib.parse", fromlist=["urlsplit"]).urlsplit(redacted).query
    ))

    assert params["symbol"] == "IBM"
    assert params["function"] == "OVERVIEW"
    assert params["api_key"] == "[REDACTED]"
    assert params["access_token"] == "[REDACTED]"
    assert params["client_secret"] == "[REDACTED]"
    assert params["x-api-key"] == "[REDACTED]"

    for secret in ("abc123", "tok456", "sec789", "key999"):
        assert secret not in redacted


def test_redact_url_embedded_credentials(evidence_service):
    url = "https://analyst:supersecret@example.com/v1/data?symbol=IBM"

    redacted = evidence_service._redact_url(url)

    assert "analyst" not in redacted
    assert "supersecret" not in redacted
    assert "example.com" in redacted
    assert "symbol=IBM" in redacted


def test_redact_url_is_case_insensitive_and_preserves_safe_parameters(evidence_service):
    url = "https://example.com/data?APIKEY=secret&Symbol=IBM&region=US"

    redacted = evidence_service._redact_url(url)

    assert "secret" not in redacted
    assert "Symbol=IBM" in redacted
    assert "region=US" in redacted

def test_metadata_only_evidence_has_no_content_hash(evidence_service):
    data = EvidenceCreate(
        publisher="Research Publisher",
        title="Company announcement",
        content=None,
    )

    evidence = evidence_service.create_evidence(data)

    assert evidence.content_hash is None
    assert evidence.title == "Company announcement"


@pytest.mark.parametrize("content", ["", "   ", "\n\t"])
def test_empty_evidence_content_is_rejected(evidence_service, content):
    data = EvidenceCreate(
        title="Invalid evidence",
        content=content,
    )

    with pytest.raises(
        ValueError,
        match="Evidence content cannot be empty or whitespace-only",
    ):
        evidence_service.create_evidence(data)


def test_content_hash_uses_original_content(evidence_service):
    import hashlib

    content = "  Revenue increased by 12%.  "
    expected = hashlib.sha256(content.encode("utf-8")).hexdigest()

    assert evidence_service._generate_hash(content) == expected

def test_create_evidence_recovers_from_concurrent_duplicate(
    session, evidence_service, monkeypatch
):
    source = DataSource(
        name="AlphaVantage",
        source_type="api",
        provider="alpha_vantage",
    )
    session.add(source)
    session.commit()

    data = EvidenceCreate(
        source_id=source.id,
        title="Revenue report",
        content="Revenue was 100M",
    )

    original = evidence_service.create_evidence(data)
    session.commit()

    original_lookup = evidence_service._find_existing_evidence
    lookup_count = 0

    def simulate_race(source_id, content_hash):
        nonlocal lookup_count
        lookup_count += 1

        if lookup_count == 1:
            return None

        return original_lookup(source_id, content_hash)

    monkeypatch.setattr(
        evidence_service,
        "_find_existing_evidence",
        simulate_race,
    )

    recovered = evidence_service.create_evidence(data)

    assert recovered.id == original.id
    assert lookup_count == 2

    # The outer transaction remains usable after savepoint recovery.
    session.add(
        Evidence(
            title="Independent evidence",
            content_hash="independent-hash",
            retrieved_at=datetime.now(UTC),
        )
    )
    session.commit()

def test_controlled_supersession_links_evidence(
    session, evidence_service
):
    original = Evidence(
        title="Original",
        content_hash="original-hash",
        retrieved_at=datetime.now(UTC),
    )
    replacement = Evidence(
        title="Corrected",
        content_hash="replacement-hash",
        retrieved_at=datetime.now(UTC),
    )
    session.add_all([original, replacement])
    session.flush()

    result = evidence_service.supersede_evidence(
        original.id, replacement.id
    )

    assert result.id == original.id
    assert result.superseded_by_id == replacement.id
    assert evidence_service.resolve_evidence(original.id).id == replacement.id


def test_controlled_supersession_rejects_self_link(
    session, evidence_service
):
    evidence = Evidence(
        title="Original",
        content_hash="self-hash",
        retrieved_at=datetime.now(UTC),
    )
    session.add(evidence)
    session.flush()

    with pytest.raises(ValueError, match="cannot supersede itself"):
        evidence_service.supersede_evidence(evidence.id, evidence.id)


def test_controlled_supersession_rejects_already_superseded_evidence(
    session, evidence_service
):
    original = Evidence(
        title="Original",
        content_hash="original-hash",
        retrieved_at=datetime.now(UTC),
    )
    replacement = Evidence(
        title="Replacement",
        content_hash="replacement-hash",
        retrieved_at=datetime.now(UTC),
    )
    another = Evidence(
        title="Another",
        content_hash="another-hash",
        retrieved_at=datetime.now(UTC),
    )
    session.add_all([original, replacement, another])
    session.flush()

    evidence_service.supersede_evidence(original.id, replacement.id)

    with pytest.raises(ValueError, match="already been superseded"):
        evidence_service.supersede_evidence(original.id, another.id)


def test_controlled_supersession_rejects_indirect_cycle(
    session, evidence_service
):
    original = Evidence(
        title="Original",
        content_hash="original-hash",
        retrieved_at=datetime.now(UTC),
    )
    replacement = Evidence(
        title="Replacement",
        content_hash="replacement-hash",
        retrieved_at=datetime.now(UTC),
    )
    session.add_all([original, replacement])
    session.flush()

    evidence_service.supersede_evidence(original.id, replacement.id)

    with pytest.raises(ValueError, match="cycle detected"):
        evidence_service.supersede_evidence(replacement.id, original.id)
