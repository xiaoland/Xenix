CREATE TABLE knowledge_index_task (
    id VARCHAR NOT NULL PRIMARY KEY,
    library_id VARCHAR NOT NULL,
    index_kinds_payload JSON NOT NULL,
    trigger VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    phase VARCHAR NOT NULL,
    profile_fingerprint VARCHAR,
    corpus_fingerprint VARCHAR,
    vector_generation_id VARCHAR,
    error_code VARCHAR,
    error_summary VARCHAR,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);
CREATE INDEX ix_knowledge_index_task_library_id
    ON knowledge_index_task (library_id);
CREATE INDEX ix_knowledge_index_task_trigger
    ON knowledge_index_task (trigger);
CREATE INDEX ix_knowledge_index_task_status
    ON knowledge_index_task (status);
CREATE INDEX ix_knowledge_index_task_phase
    ON knowledge_index_task (phase);
CREATE INDEX ix_knowledge_index_task_profile_fingerprint
    ON knowledge_index_task (profile_fingerprint);
CREATE INDEX ix_knowledge_index_task_corpus_fingerprint
    ON knowledge_index_task (corpus_fingerprint);
CREATE INDEX ix_knowledge_index_task_vector_generation_id
    ON knowledge_index_task (vector_generation_id);
CREATE INDEX ix_knowledge_index_task_error_code
    ON knowledge_index_task (error_code);
