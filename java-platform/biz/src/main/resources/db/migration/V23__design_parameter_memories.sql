-- 个人、项目、参数三元组只有一个当前版本。值取自不可变的已批准快照，不接受客户端上传。
CREATE TABLE design_parameter_memories (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id           uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    project_id        uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    memory_key        varchar(16) NOT NULL CHECK (memory_key IN ('spacing', 'count', 'speed')),
    source_session_id uuid NOT NULL REFERENCES design_sessions(id) ON DELETE CASCADE,
    snapshot_id       uuid NOT NULL REFERENCES ir_snapshots(id) ON DELETE CASCADE,
    review_id         uuid NOT NULL REFERENCES review_records(id) ON DELETE CASCADE,
    param_id          varchar(32) NOT NULL,
    updated_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, project_id, memory_key)
);
CREATE INDEX idx_design_memory_session ON design_parameter_memories(source_session_id);
CREATE INDEX idx_design_memory_snapshot ON design_parameter_memories(snapshot_id);
CREATE INDEX idx_design_memory_review ON design_parameter_memories(review_id);
