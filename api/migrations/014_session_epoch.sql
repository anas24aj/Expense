-- Bumped by "sign out everywhere" and by removing a member: every session cookie made before stops working.
ALTER TABLE users ADD COLUMN session_epoch INTEGER NOT NULL DEFAULT 0;
