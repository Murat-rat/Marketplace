-- Migration 008 - Package A2: allow My orders to refund an approved payment.
-- Run once on RDS #2 (marketplace_sensitive) as the database owner.

GRANT UPDATE (status) ON marketplace_sensitive.payments TO 'app_orders_s'@'%';

FLUSH PRIVILEGES;

SHOW GRANTS FOR 'app_orders_s'@'%';
