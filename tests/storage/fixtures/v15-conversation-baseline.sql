CREATE TABLE project (
    id VARCHAR NOT NULL PRIMARY KEY,
    name VARCHAR NOT NULL,
    description VARCHAR,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);
CREATE TABLE conversation_thread (
    id VARCHAR NOT NULL PRIMARY KEY,
    title VARCHAR,
    system_prompt VARCHAR NOT NULL,
    selected_fq_model_key VARCHAR,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);
CREATE TABLE conversation_message (
    id VARCHAR NOT NULL PRIMARY KEY,
    thread_id VARCHAR NOT NULL,
    sequence_index INTEGER NOT NULL,
    kind VARCHAR(20) NOT NULL,
    client_submission_id VARCHAR,
    content_payload JSON NOT NULL,
    text VARCHAR,
    reasoning VARCHAR,
    refusal VARCHAR,
    provider_call_id VARCHAR,
    tool_id VARCHAR,
    contract_version VARCHAR,
    arguments_payload JSON,
    scope_fingerprint VARCHAR,
    tool_call_message_id VARCHAR,
    result_status VARCHAR,
    value_payload JSON,
    error_summary VARCHAR,
    created_at DATETIME NOT NULL,
    FOREIGN KEY(thread_id) REFERENCES conversation_thread (id),
    FOREIGN KEY(tool_call_message_id) REFERENCES conversation_message (id),
    UNIQUE(thread_id, sequence_index),
    UNIQUE(thread_id, client_submission_id),
    UNIQUE(tool_call_message_id)
);
CREATE TABLE artifact (
    id VARCHAR NOT NULL PRIMARY KEY,
    kind VARCHAR(10) NOT NULL,
    title VARCHAR NOT NULL,
    absolute_path VARCHAR NOT NULL,
    mime_type VARCHAR,
    summary VARCHAR,
    preview_payload JSON,
    metadata_payload JSON NOT NULL,
    ready_to_open BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL
);
CREATE UNIQUE INDEX ux_conversation_message_pending_thread
    ON conversation_message (thread_id)
    WHERE kind='pending_llm_sampling';
