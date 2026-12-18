-- Additive, safe to repeat. Install before enabling the client retry protocol.
-- Keep receipt tombstones even when bookings or accounts are deleted.
CREATE TABLE IF NOT EXISTS client_booking_requests (
    key_digest VARCHAR(64) PRIMARY KEY,
    business_id INTEGER NOT NULL,
    actor_id INTEGER,
    fingerprint VARCHAR(64) NOT NULL,
    client_id INTEGER,
    booking_ids JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
