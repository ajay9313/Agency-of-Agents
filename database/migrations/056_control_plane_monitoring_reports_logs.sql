-- Migration 056: Least-privilege read access for task monitoring, reports, and logs

BEGIN;

-- Expose only non-secret identity columns (never password_hash) so control plane
-- audit logs and approval queues can resolve operator usernames safely.
GRANT SELECT (user_id, username, is_admin, is_enabled)
    ON security.users
    TO agency_control_plane;

COMMIT;
