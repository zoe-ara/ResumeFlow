-- Stores delivery metadata only. Do not add CV, API responses, AI text, phone, or email here.
CREATE TABLE IF NOT EXISTS company_workflow_deliveries (
    application_id TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('reserved', 'completed', 'manual_review')),
    reservation_id UUID NOT NULL,
    issue_id TEXT NULL,
    issue_url TEXT NULL,
    failure_code TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((state = 'completed') = (issue_id IS NOT NULL AND issue_url IS NOT NULL))
);
