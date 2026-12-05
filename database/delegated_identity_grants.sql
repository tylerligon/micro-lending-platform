-- Sample only. The installer provisions these two separate, named local accounts first.
-- Replace the schema name for another ODS. Binding a signer key is a separate private step.
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_delegation_begin TO 'identity_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_delegation_end TO 'identity_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_delegated_post_repayment TO 'identity_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_delegated_role_assets TO 'identity_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_prune_delegations TO 'identity_pruner'@'localhost';
