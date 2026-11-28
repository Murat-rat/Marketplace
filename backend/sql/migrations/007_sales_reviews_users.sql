-- =====================================================================
-- Migration 007 - Package D: seller sales + reviews. Run once as master.
--
-- PART 1 runs on RDS #1 (marketplace_core).
-- PART 2 runs on RDS #2 (marketplace_sensitive).
--
-- BEFORE RUNNING: replace every CHANGE_ME with a long random password
-- (python -c "import secrets; print(secrets.token_urlsafe(24))") and put the
-- same values in backend/deploy.env (SALES_*, REVIEWS_*). Never commit them.
-- =====================================================================


-- =====================================================================
-- PART 1 - RDS #1 (marketplace_core)
-- =====================================================================

-- ---------- sales: the seller's shipments, fulfilment via the procedure ----------
CREATE USER IF NOT EXISTS 'app_sales'@'%' IDENTIFIED BY 'CHANGE_ME';
GRANT SELECT ON marketplace_core.orders      TO 'app_sales'@'%';
GRANT SELECT ON marketplace_core.order_items TO 'app_sales'@'%';
GRANT SELECT ON marketplace_core.shipments   TO 'app_sales'@'%';
GRANT SELECT ON marketplace_core.products    TO 'app_sales'@'%';
GRANT EXECUTE ON PROCEDURE marketplace_core.sp_update_shipment_status TO 'app_sales'@'%';

-- seller: fulfilment moved to the sales Lambda, so app_seller no longer
-- needs to read orders/shipments or call the shipment procedure.
REVOKE IF EXISTS SELECT ON marketplace_core.orders      FROM 'app_seller'@'%' IGNORE UNKNOWN USER;
REVOKE IF EXISTS SELECT ON marketplace_core.order_items FROM 'app_seller'@'%' IGNORE UNKNOWN USER;
REVOKE IF EXISTS SELECT ON marketplace_core.shipments   FROM 'app_seller'@'%' IGNORE UNKNOWN USER;
REVOKE IF EXISTS EXECUTE ON PROCEDURE marketplace_core.sp_update_shipment_status
    FROM 'app_seller'@'%' IGNORE UNKNOWN USER;

-- ---------- reviews: author first name only (never email, phone, ...) ----------
GRANT SELECT (id, name) ON marketplace_core.users TO 'app_reviews'@'%';

FLUSH PRIVILEGES;

-- Check:
SHOW GRANTS FOR 'app_sales'@'%';
SHOW GRANTS FOR 'app_seller'@'%';
SHOW GRANTS FOR 'app_reviews'@'%';


-- =====================================================================
-- PART 2 - RDS #2 (marketplace_sensitive)
-- =====================================================================

-- ---------- sales: refund the payment when a return cancels the order ----------
CREATE USER IF NOT EXISTS 'app_sales_s'@'%' IDENTIFIED BY 'CHANGE_ME';
GRANT SELECT (id, order_id, status) ON marketplace_sensitive.payments TO 'app_sales_s'@'%';
GRANT UPDATE (status)               ON marketplace_sensitive.payments TO 'app_sales_s'@'%';

FLUSH PRIVILEGES;

-- Check:
SHOW GRANTS FOR 'app_sales_s'@'%';
