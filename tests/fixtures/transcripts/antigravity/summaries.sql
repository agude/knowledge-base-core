CREATE TABLE conversation_summaries (
    conversation_id text PRIMARY KEY,
    workspace_uris text NOT NULL,
    parent_conversation_id text NOT NULL DEFAULT ''
);

INSERT INTO conversation_summaries (conversation_id, workspace_uris, parent_conversation_id)
VALUES
    ('ag-main-1', '["file:///fixture/antigravity-project"]', ''),
    ('ag-sub-1', '["file:///fixture/antigravity-project"]', 'ag-main-1');
