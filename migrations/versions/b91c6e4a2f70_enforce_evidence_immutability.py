"""Enforce immutable evidence and controlled supersession."""

from alembic import op

revision = "b91c6e4a2f70"
down_revision = "a824ddd5c459"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Prevent parent deletion from silently changing evidence provenance.
    op.drop_constraint(
        "evidence_document_id_fkey", "evidence", type_="foreignkey"
    )
    op.create_foreign_key(
        "evidence_document_id_fkey",
        "evidence", "research_documents",
        ["document_id"], ["id"],
        ondelete="RESTRICT",
    )

    op.drop_constraint(
        "evidence_source_id_fkey", "evidence", type_="foreignkey"
    )
    op.create_foreign_key(
        "evidence_source_id_fkey",
        "evidence", "data_sources",
        ["source_id"], ["id"],
        ondelete="RESTRICT",
    )

    op.drop_constraint(
        "fk_evidence_entity_id_companies", "evidence",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_evidence_entity_id_companies",
        "evidence", "companies",
        ["entity_id"], ["id"],
        ondelete="RESTRICT",
    )

    op.drop_constraint(
        "fk_evidence_superseded_by_id_evidence",
        "evidence", type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_evidence_superseded_by_id_evidence",
        "evidence", "evidence",
        ["superseded_by_id"], ["id"],
        ondelete="RESTRICT",
    )

    op.execute("""
        CREATE FUNCTION prevent_evidence_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION
                'Evidence records cannot be deleted'
                USING ERRCODE = '55000';
        END;
        $$ LANGUAGE plpgsql;
    """)

    op.execute("""
        CREATE FUNCTION protect_evidence_update()
        RETURNS TRIGGER AS $$
        DECLARE
            creates_cycle BOOLEAN;
        BEGIN
            -- Only superseded_by_id may change.
            IF (to_jsonb(NEW) - 'superseded_by_id')
                IS DISTINCT FROM
               (to_jsonb(OLD) - 'superseded_by_id') THEN
                RAISE EXCEPTION
                    'Evidence content and provenance are immutable'
                    USING ERRCODE = '55000';
            END IF;

            -- Exactly one transition: NULL -> valid successor.
            IF OLD.superseded_by_id IS NOT NULL
                OR NEW.superseded_by_id IS NULL
                OR NEW.superseded_by_id = OLD.id THEN
                RAISE EXCEPTION
                    'Evidence supersession can only be assigned once'
                    USING ERRCODE = '55000';
            END IF;

            -- Serialize supersession changes to prevent concurrent cycles.
            PERFORM pg_advisory_xact_lock(7242026, 1);

            WITH RECURSIVE chain(id, next_id, path, cycle) AS (
                SELECT
                    e.id,
                    e.superseded_by_id,
                    ARRAY[e.id],
                    FALSE
                FROM evidence e
                WHERE e.id = NEW.superseded_by_id

                UNION ALL

                SELECT
                    e.id,
                    e.superseded_by_id,
                    c.path || e.id,
                    e.id = ANY(c.path)
                FROM evidence e
                JOIN chain c ON e.id = c.next_id
                WHERE c.next_id IS NOT NULL
                  AND NOT c.cycle
            )
            SELECT EXISTS (
                SELECT 1
                FROM chain
                WHERE id = OLD.id OR cycle
            )
            INTO creates_cycle;

            IF creates_cycle THEN
                RAISE EXCEPTION
                    'Evidence supersession would create a cycle'
                    USING ERRCODE = '23514';
            END IF;

            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
    """)

    op.execute("""
        CREATE TRIGGER evidence_prevent_delete
        BEFORE DELETE ON evidence
        FOR EACH ROW
        EXECUTE FUNCTION prevent_evidence_mutation();
    """)

    op.execute("""
        CREATE TRIGGER evidence_protect_update
        BEFORE UPDATE ON evidence
        FOR EACH ROW
        EXECUTE FUNCTION protect_evidence_update();
    """)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS evidence_protect_update ON evidence"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS evidence_prevent_delete ON evidence"
    )
    op.execute("DROP FUNCTION IF EXISTS protect_evidence_update()")
    op.execute("DROP FUNCTION IF EXISTS prevent_evidence_mutation()")

    op.drop_constraint(
        "fk_evidence_superseded_by_id_evidence",
        "evidence", type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_evidence_superseded_by_id_evidence",
        "evidence", "evidence",
        ["superseded_by_id"], ["id"],
        ondelete="SET NULL",
    )

    op.drop_constraint(
        "fk_evidence_entity_id_companies", "evidence",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_evidence_entity_id_companies",
        "evidence", "companies",
        ["entity_id"], ["id"],
        ondelete="SET NULL",
    )

    op.drop_constraint(
        "evidence_source_id_fkey", "evidence", type_="foreignkey"
    )
    op.create_foreign_key(
        "evidence_source_id_fkey",
        "evidence", "data_sources",
        ["source_id"], ["id"],
        ondelete="SET NULL",
    )

    op.drop_constraint(
        "evidence_document_id_fkey", "evidence", type_="foreignkey"
    )
    op.create_foreign_key(
        "evidence_document_id_fkey",
        "evidence", "research_documents",
        ["document_id"], ["id"],
        ondelete="SET NULL",
    )
