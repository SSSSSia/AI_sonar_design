-- The WS subscriber, inbox and CAD endpoints share the same resource test.
CREATE FUNCTION can_read_design(p_user uuid, p_session text) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
      SELECT 1 FROM users u JOIN design_sessions d ON d.id=CASE WHEN p_session ~ '^[0-9a-fA-F]{32}$|^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$' THEN p_session::uuid END
        JOIN projects p ON p.id=d.project_id
      WHERE u.id=p_user AND u.status='active'
        AND (p.owner_id=u.id
          OR EXISTS (SELECT 1 FROM project_members pm WHERE pm.user_id=u.id AND pm.project_id=p.id)
          OR EXISTS (SELECT 1 FROM user_roles ur JOIN roles r ON ur.role_id=r.id
                     WHERE ur.user_id=u.id AND r.code='admin'))
    );
$$;

-- Durable cleanup inventory survives deletion of the originating document.
CREATE TABLE kb_document_cleanup (
    doc_id text PRIMARY KEY,
    bucket text NOT NULL,
    object_key text NOT NULL,
    remaining jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    touched_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempts int NOT NULL DEFAULT 0
);
