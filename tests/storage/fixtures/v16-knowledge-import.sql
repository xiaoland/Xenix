CREATE TABLE knowledge_document (
    id VARCHAR NOT NULL PRIMARY KEY,
    library_id VARCHAR NOT NULL,
    title VARCHAR NOT NULL,
    source_artifact_id VARCHAR,
    canonical_generation_id VARCHAR NOT NULL,
    active BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    FOREIGN KEY(source_artifact_id) REFERENCES artifact (id)
);
CREATE TABLE knowledge_unit (
    id VARCHAR NOT NULL PRIMARY KEY,
    document_id VARCHAR NOT NULL,
    canonical_generation_id VARCHAR NOT NULL,
    ordinal INTEGER NOT NULL,
    text VARCHAR NOT NULL,
    search_text VARCHAR NOT NULL,
    locator_payload JSON NOT NULL,
    created_at DATETIME NOT NULL,
    CONSTRAINT uq_knowledge_unit_generation_ordinal
        UNIQUE (document_id, canonical_generation_id, ordinal),
    FOREIGN KEY(document_id) REFERENCES knowledge_document (id)
);
CREATE TABLE knowledge_import (
    id VARCHAR NOT NULL PRIMARY KEY,
    library_id VARCHAR NOT NULL,
    original_file_name VARCHAR NOT NULL,
    source_format VARCHAR NOT NULL,
    source_sha256 VARCHAR,
    status VARCHAR NOT NULL,
    document_id VARCHAR,
    source_artifact_id VARCHAR,
    canonical_path VARCHAR,
    reused_existing BOOLEAN NOT NULL,
    error_code VARCHAR,
    error_summary VARCHAR,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    FOREIGN KEY(document_id) REFERENCES knowledge_document (id),
    FOREIGN KEY(source_artifact_id) REFERENCES artifact (id)
);
CREATE VIRTUAL TABLE knowledge_unit_fts USING fts5(
    unit_id UNINDEXED, title, search_text, tokenize='unicode61'
);
CREATE INDEX ix_knowledge_document_library_id ON knowledge_document (library_id);
CREATE INDEX ix_knowledge_document_title ON knowledge_document (title);
CREATE INDEX ix_knowledge_document_source_artifact_id
    ON knowledge_document (source_artifact_id);
CREATE INDEX ix_knowledge_document_canonical_generation_id
    ON knowledge_document (canonical_generation_id);
CREATE INDEX ix_knowledge_document_active ON knowledge_document (active);
CREATE INDEX ix_knowledge_unit_document_id ON knowledge_unit (document_id);
CREATE INDEX ix_knowledge_unit_canonical_generation_id
    ON knowledge_unit (canonical_generation_id);
CREATE INDEX ix_knowledge_unit_ordinal ON knowledge_unit (ordinal);
CREATE INDEX ix_knowledge_import_library_id ON knowledge_import (library_id);
CREATE INDEX ix_knowledge_import_source_format ON knowledge_import (source_format);
CREATE INDEX ix_knowledge_import_source_sha256 ON knowledge_import (source_sha256);
CREATE INDEX ix_knowledge_import_status ON knowledge_import (status);
CREATE INDEX ix_knowledge_import_document_id ON knowledge_import (document_id);
CREATE INDEX ix_knowledge_import_source_artifact_id
    ON knowledge_import (source_artifact_id);
CREATE INDEX ix_knowledge_import_error_code ON knowledge_import (error_code);
