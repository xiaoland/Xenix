ALTER TABLE knowledge_document ADD COLUMN source_sha256 VARCHAR;
ALTER TABLE knowledge_document ADD COLUMN source_format VARCHAR;
ALTER TABLE knowledge_document ADD COLUMN canonical_path VARCHAR;
CREATE INDEX ix_knowledge_document_source_sha256
    ON knowledge_document (source_sha256);
CREATE INDEX ix_knowledge_document_source_format
    ON knowledge_document (source_format);
CREATE UNIQUE INDEX uq_knowledge_document_library_source_sha256
    ON knowledge_document (library_id, source_sha256);
