#!/usr/bin/env bash
# One presentation entry point. Creates ONLY a new isolated demo database.
# Refuse an existing name; leave the DB on success/failure for inspection.
set -e
mysql="${MYSQL_BIN:-/usr/local/mysql/bin/mysql}"
login="${MYSQL_LOGIN_PATH:-cs437}"
"$mysql" --login-path="$login" --execute="CREATE DATABASE micro_lending_midterm_test CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;"
bash build/build_database.sh --sample micro_lending_midterm_test
"$mysql" --login-path="$login" micro_lending_midterm_test < tests/sql/midterm_demo.sql
"$mysql" --login-path="$login" micro_lending_midterm_test < tests/sql/entitlements.sql
"$mysql" --login-path="$login" micro_lending_midterm_test < tests/sql/request_workflow.sql
