CREATE TABLE knowledge_vector_generation (
    id VARCHAR NOT NULL PRIMARY KEY,
    library_id VARCHAR NOT NULL,
    corpus_fingerprint VARCHAR NOT NULL,
    profile_fingerprint VARCHAR NOT NULL,
    provider_key VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    dimensions INTEGER NOT NULL,
    distance_metric VARCHAR NOT NULL,
    relative_path VARCHAR NOT NULL,
    unit_count INTEGER NOT NULL,
    created_at DATETIME NOT NULL
);
CREATE INDEX ix_knowledge_vector_generation_library_id
    ON knowledge_vector_generation (library_id);
CREATE INDEX ix_knowledge_vector_generation_corpus_fingerprint
    ON knowledge_vector_generation (corpus_fingerprint);
CREATE INDEX ix_knowledge_vector_generation_profile_fingerprint
    ON knowledge_vector_generation (profile_fingerprint);
CREATE INDEX ix_knowledge_vector_generation_lookup
    ON knowledge_vector_generation
    (library_id, profile_fingerprint, corpus_fingerprint, created_at);
