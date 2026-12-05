-- Metadata only; never store browser cookies, tokens, CV body, PDF, phone, or email here.
ALTER TABLE company_workflow_deliveries ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'jobvision';
ALTER TABLE company_workflow_deliveries ADD COLUMN IF NOT EXISTS pipeline_id TEXT;
ALTER TABLE company_workflow_deliveries ADD COLUMN IF NOT EXISTS candidate_id TEXT;
ALTER TABLE company_workflow_deliveries ADD COLUMN IF NOT EXISTS delivery_key TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS company_workflow_delivery_key_unique
    ON company_workflow_deliveries(delivery_key) WHERE delivery_key IS NOT NULL;
