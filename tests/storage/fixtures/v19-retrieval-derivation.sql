ALTER TABLE knowledge_document ADD COLUMN retrieval_generation_id VARCHAR;
ALTER TABLE knowledge_document ADD COLUMN retrieval_status
    VARCHAR NOT NULL DEFAULT 'pending';
CREATE INDEX ix_knowledge_document_retrieval_generation_id
    ON knowledge_document (retrieval_generation_id);
CREATE INDEX ix_knowledge_document_retrieval_status
    ON knowledge_document (retrieval_status);
UPDATE knowledge_document
SET retrieval_generation_id=canonical_generation_id,
    retrieval_status='ready'
WHERE EXISTS (
    SELECT 1
    FROM knowledge_unit
    WHERE knowledge_unit.document_id=knowledge_document.id
      AND knowledge_unit.canonical_generation_id=
          knowledge_document.canonical_generation_id
);

ALTER TABLE knowledge_import ADD COLUMN phase
    VARCHAR NOT NULL DEFAULT 'queued';
ALTER TABLE knowledge_import ADD COLUMN attempt_number
    INTEGER NOT NULL DEFAULT 1;
ALTER TABLE knowledge_import ADD COLUMN retry_of VARCHAR;
ALTER TABLE knowledge_import ADD COLUMN planned_document_id VARCHAR;
ALTER TABLE knowledge_import ADD COLUMN canonical_generation_id VARCHAR;
ALTER TABLE knowledge_import ADD COLUMN envelope_sha256 VARCHAR;
ALTER TABLE knowledge_import ADD COLUMN content_ir_sha256 VARCHAR;
ALTER TABLE knowledge_import ADD COLUMN retryable
    BOOLEAN NOT NULL DEFAULT 0;
ALTER TABLE knowledge_import ADD COLUMN cancel_requested
    BOOLEAN NOT NULL DEFAULT 0;
CREATE INDEX ix_knowledge_import_phase ON knowledge_import (phase);
CREATE INDEX ix_knowledge_import_retry_of ON knowledge_import (retry_of);
CREATE INDEX ix_knowledge_import_planned_document_id
    ON knowledge_import (planned_document_id);
CREATE INDEX ix_knowledge_import_canonical_generation_id
    ON knowledge_import (canonical_generation_id);
UPDATE knowledge_import
SET planned_document_id=document_id
WHERE planned_document_id IS NULL AND document_id IS NOT NULL;
UPDATE knowledge_import
SET canonical_generation_id=(
    SELECT knowledge_document.canonical_generation_id
    FROM knowledge_document
    WHERE knowledge_document.id=knowledge_import.document_id
)
WHERE canonical_generation_id IS NULL AND document_id IS NOT NULL;

CREATE TABLE knowledge_canonical_generation (
    id VARCHAR NOT NULL PRIMARY KEY,
    document_id VARCHAR NOT NULL,
    import_id VARCHAR,
    source_artifact_id VARCHAR,
    library_id VARCHAR NOT NULL,
    source_sha256 VARCHAR NOT NULL,
    source_format VARCHAR NOT NULL,
    media_type VARCHAR,
    display_name VARCHAR NOT NULL,
    envelope_sha256 VARCHAR NOT NULL,
    content_ir_sha256 VARCHAR NOT NULL,
    relative_path VARCHAR NOT NULL,
    schema_version INTEGER NOT NULL,
    pipeline_payload JSON NOT NULL,
    warnings_payload JSON NOT NULL,
    compatibility_state VARCHAR NOT NULL DEFAULT 'verified',
    created_at DATETIME NOT NULL,
    FOREIGN KEY(document_id) REFERENCES knowledge_document (id),
    FOREIGN KEY(import_id) REFERENCES knowledge_import (id),
    FOREIGN KEY(source_artifact_id) REFERENCES artifact (id)
);
CREATE INDEX ix_knowledge_canonical_generation_document_id
    ON knowledge_canonical_generation (document_id);
CREATE INDEX ix_knowledge_canonical_generation_import_id
    ON knowledge_canonical_generation (import_id);
CREATE INDEX ix_knowledge_canonical_generation_source_artifact_id
    ON knowledge_canonical_generation (source_artifact_id);
CREATE INDEX ix_knowledge_canonical_generation_library_id
    ON knowledge_canonical_generation (library_id);
CREATE INDEX ix_knowledge_canonical_generation_source_sha256
    ON knowledge_canonical_generation (source_sha256);
CREATE INDEX ix_knowledge_canonical_generation_source_format
    ON knowledge_canonical_generation (source_format);
CREATE INDEX ix_knowledge_canonical_generation_envelope_sha256
    ON knowledge_canonical_generation (envelope_sha256);
CREATE INDEX ix_knowledge_canonical_generation_content_ir_sha256
    ON knowledge_canonical_generation (content_ir_sha256);
CREATE INDEX ix_knowledge_canonical_generation_compatibility_state
    ON knowledge_canonical_generation (compatibility_state);

CREATE TABLE knowledge_derivation (
    id VARCHAR NOT NULL PRIMARY KEY,
    document_id VARCHAR NOT NULL,
    canonical_generation_id VARCHAR NOT NULL,
    import_id VARCHAR,
    status VARCHAR NOT NULL,
    phase VARCHAR NOT NULL,
    attempt_number INTEGER NOT NULL,
    retry_of VARCHAR,
    error_code VARCHAR,
    error_summary VARCHAR,
    retryable BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    FOREIGN KEY(document_id) REFERENCES knowledge_document (id),
    FOREIGN KEY(canonical_generation_id)
        REFERENCES knowledge_canonical_generation (id),
    FOREIGN KEY(import_id) REFERENCES knowledge_import (id),
    FOREIGN KEY(retry_of) REFERENCES knowledge_derivation (id)
);
CREATE INDEX ix_knowledge_derivation_document_id
    ON knowledge_derivation (document_id);
CREATE INDEX ix_knowledge_derivation_canonical_generation_id
    ON knowledge_derivation (canonical_generation_id);
CREATE INDEX ix_knowledge_derivation_import_id
    ON knowledge_derivation (import_id);
CREATE INDEX ix_knowledge_derivation_status
    ON knowledge_derivation (status);
CREATE INDEX ix_knowledge_derivation_phase
    ON knowledge_derivation (phase);
CREATE INDEX ix_knowledge_derivation_retry_of
    ON knowledge_derivation (retry_of);
CREATE INDEX ix_knowledge_derivation_error_code
    ON knowledge_derivation (error_code);
CREATE INDEX ix_knowledge_derivation_lookup
    ON knowledge_derivation
    (document_id, canonical_generation_id, created_at);
