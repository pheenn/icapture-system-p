-- The old reset script could drop existing vehicle and transaction records.
-- Use a separate empty simulation database for a fresh installation.
SELECT 'No data changed. Use backend/install_lto.py with a fresh demo database.' AS instructions;
