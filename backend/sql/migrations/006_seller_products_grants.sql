-- =====================================================================
-- Migration 006 - Package C: seller products + photos
-- (RDS #1, marketplace_core). Run once as master.
--
-- app_seller could INSERT and UPDATE every column of products, so a
-- compromised seller Lambda could forge average_rating, review_count,
-- published_at or move a product to another seller_id. From now on it may
-- only write the columns a seller really manages. Nothing else changes.
-- IF EXISTS keeps the file safe to run again (MySQL 8.0.30+, like 007).
-- =====================================================================

REVOKE IF EXISTS UPDATE ON marketplace_core.products FROM 'app_seller'@'%' IGNORE UNKNOWN USER;
GRANT UPDATE (category_id, name, description, price, stock, is_active)
    ON marketplace_core.products TO 'app_seller'@'%';

REVOKE IF EXISTS INSERT ON marketplace_core.products FROM 'app_seller'@'%' IGNORE UNKNOWN USER;
GRANT INSERT (seller_id, category_id, name, description, price, stock, is_active)
    ON marketplace_core.products TO 'app_seller'@'%';

FLUSH PRIVILEGES;

-- Check:
SHOW GRANTS FOR 'app_seller'@'%';
