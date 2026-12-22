CREATE TABLE project (
    id VARCHAR NOT NULL PRIMARY KEY,
    name VARCHAR NOT NULL,
    description VARCHAR,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);
CREATE TABLE agent_thread (
    id VARCHAR NOT NULL PRIMARY KEY,
    title VARCHAR,
    system_prompt VARCHAR NOT NULL,
    selected_fq_model_key VARCHAR,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);
CREATE TABLE agent_turn (
    id VARCHAR NOT NULL PRIMARY KEY,
    thread_id VARCHAR NOT NULL REFERENCES agent_thread(id),
    sequence_index INTEGER NOT NULL,
    status VARCHAR,
    user_message_id VARCHAR REFERENCES agent_message(id),
    created_at DATETIME NOT NULL,
    ended_at DATETIME,
    updated_at DATETIME NOT NULL
);
CREATE TABLE agent_message (
    id VARCHAR NOT NULL PRIMARY KEY,
    thread_id VARCHAR NOT NULL REFERENCES agent_thread(id),
    turn_id VARCHAR REFERENCES agent_turn(id),
    sequence_index INTEGER NOT NULL,
    kind VARCHAR,
    ui_author VARCHAR,
    content_blocks JSON NOT NULL,
    provider_payload JSON NOT NULL,
    status VARCHAR,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    finalized_at DATETIME
);
CREATE TABLE agent_run (
    id VARCHAR NOT NULL PRIMARY KEY,
    thread_id VARCHAR NOT NULL REFERENCES agent_thread(id),
    turn_id VARCHAR NOT NULL REFERENCES agent_turn(id),
    status VARCHAR,
    provider_name VARCHAR,
    started_at DATETIME NOT NULL,
    finished_at DATETIME,
    error_summary VARCHAR,
    usage_payload JSON
);
CREATE TABLE agent_tool_call (
    id VARCHAR NOT NULL PRIMARY KEY,
    thread_id VARCHAR NOT NULL REFERENCES agent_thread(id),
    turn_id VARCHAR NOT NULL REFERENCES agent_turn(id),
    request_message_id VARCHAR NOT NULL REFERENCES agent_message(id),
    result_message_id VARCHAR REFERENCES agent_message(id),
    tool_name VARCHAR,
    status VARCHAR,
    arguments_payload JSON NOT NULL,
    result_payload JSON,
    error_summary VARCHAR,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);
CREATE TABLE agent_turn_completion_guard (
    id VARCHAR NOT NULL PRIMARY KEY,
    turn_id VARCHAR NOT NULL REFERENCES agent_turn(id),
    attempt_index INTEGER,
    input JSON NOT NULL,
    output JSON NOT NULL,
    created_at DATETIME NOT NULL
);
CREATE TABLE agent_provider_request (
    id VARCHAR NOT NULL PRIMARY KEY,
    thread_id VARCHAR NOT NULL REFERENCES agent_thread(id),
    turn_id VARCHAR NOT NULL REFERENCES agent_turn(id),
    run_id VARCHAR REFERENCES agent_run(id),
    provider_name VARCHAR,
    model VARCHAR,
    request_kind VARCHAR,
    status VARCHAR,
    input_message_ids JSON NOT NULL,
    output_message_ids JSON NOT NULL,
    usage_payload JSON,
    created_at DATETIME NOT NULL,
    completed_at DATETIME
);
CREATE TABLE artifact (
    id VARCHAR NOT NULL PRIMARY KEY,
    thread_id VARCHAR REFERENCES agent_thread(id),
    turn_id VARCHAR REFERENCES agent_turn(id),
    message_id VARCHAR REFERENCES agent_message(id),
    tool_call_id VARCHAR REFERENCES agent_tool_call(id),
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
