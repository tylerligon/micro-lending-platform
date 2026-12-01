#!/usr/bin/env bash
# Run from the repository root after setup_local.sh creates an empty development DB.
# See database/manifest.txt for the SQL order. Stop on errors; never replace tables.
set -e

mysql="${MYSQL_BIN:-/usr/local/mysql/bin/mysql}"
login="${MYSQL_LOGIN_PATH:-cs437}"
while IFS= read -r path; do
    case "$path" in
        ''|'#'*|database/00_create_database.sql) continue ;;
    esac
    "$mysql" --login-path="$login" micro_lending_dev < "$path"
done < database/manifest.txt
