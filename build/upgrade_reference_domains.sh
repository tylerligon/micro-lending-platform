#!/usr/bin/env bash
# Offline cutover after the signed financing report is installed.
set -euo pipefail
cd "$(dirname "$0")/.."
db=${MYSQL_DATABASE:-micro_lending_midterm_demo}
[[ $db =~ ^[A-Za-z0-9_]+$ ]] || exit 2
client=("${MYSQL_BIN:-mysql}" "--login-path=${MYSQL_LOGIN_PATH:-cs437}" "--database=$db")
if [[ -n ${MYSQL_UNIX_SOCKET:-} ]]; then client+=(--protocol=SOCKET "--socket=$MYSQL_UNIX_SOCKET"); fi
if [[ -n ${MYSQL_ADMIN_USER:-} ]]; then client+=("--user=$MYSQL_ADMIN_USER"); fi
ready=$("${client[@]}" -Ns -e "SELECT COUNT(*)=1 AND MAX(CHARACTER_MAXIMUM_LENGTH)=16 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='IndicatorValue' AND COLUMN_NAME='ValueCode'")
[[ $ready == 1 ]] || { echo 'Expected the predecessor reference catalogue' >&2; exit 1; }
"${client[@]}" < database/02_programmability/063_reference_domains.sql
MYSQL_DATABASE="$db" bash build/upgrade_workflow_actions.sh
"${client[@]}" < database/05_validation/010_object_validation.sql
