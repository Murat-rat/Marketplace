-- =====================================================================
-- Migration 006 - Package C: seller products + photos
-- (RDS #1, marketplace_core). Run once as master.
--
-- app_seller could INSERT and UPDATE every column of products, so a
-- compromised seller Lambda could forge average_rating, review_count,
-- published_at or move a product to another seller_id. From now on it may
-- only write the columns a seller really manages, and on `sellers` it may
-- only read id/is_active (see the end of the file).
-- IF EXISTS keeps the file safe to run again (MySQL 8.0.30+, like 007).
-- =====================================================================

REVOKE IF EXISTS UPDATE ON marketplace_core.products FROM 'app_seller'@'%' IGNORE UNKNOWN USER;
GRANT UPDATE (category_id, name, description, price, stock, is_active)
    ON marketplace_core.products TO 'app_seller'@'%';

REVOKE IF EXISTS INSERT ON marketplace_core.products FROM 'app_seller'@'%' IGNORE UNKNOWN USER;
GRANT INSERT (seller_id, category_id, name, description, price, stock, is_active)
    ON marketplace_core.products TO 'app_seller'@'%';

-- sellers: app_seller had SELECT and UPDATE on the WHOLE table (any store's
-- owner, name, is_active...). The seller Lambda only checks whether the
-- caller's own store is still active, so it may now read just id/is_active
-- and change nothing.
REVOKE IF EXISTS SELECT, UPDATE ON marketplace_core.sellers FROM 'app_seller'@'%' IGNORE UNKNOWN USER;
GRANT SELECT (id, is_active) ON marketplace_core.sellers TO 'app_seller'@'%';

FLUSH PRIVILEGES;

-- Check:
SHOW GRANTS FOR 'app_seller'@'%';
