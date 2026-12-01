#!/usr/bin/env bash
# Run from the repository root after setup_local.sh creates an empty development DB.
# See database/manifest.txt for the SQL order. Stop on errors; never replace tables.
set -euo pipefail

mysql="${MYSQL_BIN:-/usr/local/mysql/bin/mysql}"
login="${MYSQL_LOGIN_PATH:-cs437}"
db=micro_lending_dev
if [[ $# -ne 0 ]]; then
    if [[ $# -ne 2 || $1 != --sample || ( $2 != micro_lending_midterm_demo && $2 != micro_lending_midterm_test ) ]]; then
        echo 'Usage: build_database.sh [--sample micro_lending_midterm_demo|micro_lending_midterm_test]' >&2
        exit 2
    fi
    db=$2
fi
while IFS= read -r path; do
    case "$path" in
        '# database/04_seed/020_midterm_sample_data.sql')
            [[ "$db" != micro_lending_dev ]] || continue
            path=${path#\# }
            ;;
        ''|'#'*|database/00_create_database.sql) continue ;;
    esac
    "$mysql" --login-path="$login" "$db" < "$path"
done < database/manifest.txt
