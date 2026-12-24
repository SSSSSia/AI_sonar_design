-- Presentation choices only. No free text, engineering parameters or approval policy.
CREATE TABLE design_user_preferences (
    user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    report_format varchar(4) NOT NULL CHECK (report_format IN ('pdf', 'docx')),
    expand_evidence boolean NOT NULL,
    expand_trace boolean NOT NULL,
    version bigint NOT NULL CHECK (version > 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);
