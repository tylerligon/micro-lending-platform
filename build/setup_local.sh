#!/usr/bin/env bash
# Run from the repository root. Create the database once, before building tables.
# Stop if a command fails, so later steps do not run after an error.
set -e

mysql="${MYSQL_BIN:-/usr/local/mysql/bin/mysql}"
login="${MYSQL_LOGIN_PATH:-cs437}"

# The saved cs437 login contains our local connection settings; no password here.
# < sends the SQL file to MySQL for execution.
"$mysql" --login-path="$login" < database/00_create_database.sql

# The database name selects where the temporary environment checks run.
"$mysql" --login-path="$login" micro_lending_dev < tests/sql/environment.sql
