#!/usr/bin/env bash
# Run from repository root. Refuse to reuse an existing DB; retain failures for inspection.
set -euo pipefail
"${PYTHON_BIN:-python3}" -m unittest discover -s tests -p test_assessment_worker.py
mysql_bin="${MYSQL_BIN:-/usr/local/mysql/bin/mysql}"
login_path="${MYSQL_LOGIN_PATH:-cs437}"
db=micro_lending_assessment_test
"$mysql_bin" --login-path="$login_path" -e "CREATE DATABASE $db CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
while IFS= read -r file; do
  case "$file" in
    database/00_create_database.sql|'#'*|'') continue ;;
  esac
  "$mysql_bin" --login-path="$login_path" "$db" < "$file"
done < database/manifest.txt
"$mysql_bin" --login-path="$login_path" "$db" < tests/sql/assessment.sql
"${PYTHON_BIN:-python3}" tests/assessment/live_worker.py
"$mysql_bin" --login-path="$login_path" -e "DROP DATABASE $db"
