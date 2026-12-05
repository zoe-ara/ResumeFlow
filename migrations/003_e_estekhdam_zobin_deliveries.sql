-- Metadata only: do not store CV contents or credentials in this table.
CREATE TABLE e_estekhdam_zobin_deliveries (
    application_key TEXT PRIMARY KEY,
    pipeline_id TEXT NOT NULL,
    applicant_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('reserved', 'completed', 'manual_review')),
    zobin_issue_key TEXT,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX e_estekhdam_zobin_pipeline_applicant_idx
    ON e_estekhdam_zobin_deliveries(pipeline_id, applicant_id);
