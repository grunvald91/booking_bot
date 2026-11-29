-- Apply before deploying the Studio booking write API. Safe to repeat.
-- The receipt is retained after booking deletion; no contact data is stored.
CREATE TABLE IF NOT EXISTS studio_booking_requests (
    request_id VARCHAR(32) PRIMARY KEY,
    business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    actor_id INTEGER NOT NULL REFERENCES users(id),
    fingerprint VARCHAR(64) NOT NULL,
    booking_id INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_studio_booking_requests_business_id
    ON studio_booking_requests (business_id);

-- Existing installations may already have the receipt table.
ALTER TABLE studio_booking_requests ADD COLUMN IF NOT EXISTS operation VARCHAR(16) NOT NULL DEFAULT 'create';
