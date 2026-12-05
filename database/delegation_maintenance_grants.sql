-- Provision a dedicated local maintenance login privately before applying.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_prune_delegations TO 'identity_pruner'@'localhost';
