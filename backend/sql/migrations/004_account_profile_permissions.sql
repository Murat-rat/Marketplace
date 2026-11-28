-- Package A (Account): least-privilege profile permissions for app_account.
-- Run on RDS #1 (marketplace_core) as the database administrator.

GRANT SELECT (id, name, email, phone), UPDATE (name, phone)
  ON marketplace_core.users TO 'app_account'@'%';

GRANT SELECT (user_id, store_name)
  ON marketplace_core.sellers TO 'app_account'@'%';

FLUSH PRIVILEGES;
