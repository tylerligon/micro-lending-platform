#!/usr/bin/env bash
# Resolve an exact local Git tag before running anything from the selected source.
set -euo pipefail
umask 077

if [[ $# -lt 2 || $# -gt 3 ]]; then
    printf 'Usage: bash build/evaluate_release.sh TAG /absolute/new-output-dir [EXPECTED_COMMIT_SHA]\n' >&2
    exit 2
fi

tag=$1
target=$2
expected=${3:-}
git_tag() {
    # Always select the repository containing this script, even inside another worktree.
    env -u GIT_DIR -u GIT_WORK_TREE -u GIT_COMMON_DIR -u GIT_INDEX_FILE \
        -u GIT_OBJECT_DIRECTORY -u GIT_ALTERNATE_OBJECT_DIRECTORIES \
        git --no-replace-objects -C "$repo" "$@"
}

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
if [[ $target != /* || $target == */ ]]; then
    printf 'Choose an absolute output directory without a trailing slash.\n' >&2
    exit 2
fi
parent=$(cd -- "$(dirname -- "$target")" && pwd -P) || exit 2
output="$parent/${target##*/}"
case "$output" in
    "$repo"|"$repo/"*) printf 'Place release output outside the checkout.\n' >&2; exit 2 ;;
esac
if ! mkdir -- "$output"; then
    printf 'Output must be a new directory. Choose another path.\n' >&2
    exit 2
fi

log() {
    printf '%s bootstrap %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*" | tee -a "$output/build.log"
}
fail() {
    log "FAILED $*"
    exit 1
}
source_dir=
git_tree=
driver_pid=
finish() {
    local status=$?
    if [[ -n $source_dir ]]; then rm -rf -- "$source_dir"; fi
    if [[ -n $git_tree ]]; then rm -f -- "$git_tree"; fi
    log "Finished with exit $status"
}
interrupt() {
    local name=$1 status=$2
    trap '' INT TERM
    if [[ -n $driver_pid ]]; then
        kill -s "$name" "$driver_pid" 2>/dev/null || true
        wait "$driver_pid" || true
    fi
    log "Interrupted by $name. Inspect the outcome record and any partial DDL."
    exit "$status"
}
trap finish EXIT
trap 'interrupt INT 130' INT
trap 'interrupt TERM 143' TERM
log "Started"
for tool in git tar; do
    command -v "$tool" >/dev/null || fail "Missing tool: $tool. Install it and retry with a new output directory."
done
if [[ ! $tag =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$ ]]; then
    fail 'Invalid tag label. Pass an exact short Git tag such as v1.0.0.'
fi
ref="refs/tags/$tag"
git_tag check-ref-format "$ref" >/dev/null 2>&1 || fail "Invalid exact Git tag: $tag."
log "Requested tag $tag"
tag_object=$(git_tag show-ref --verify --hash "$ref" 2>/dev/null) ||
    fail "Exact tag $tag is missing. Fetch refs/tags/$tag from your reviewed remote."
commit=$(git_tag rev-parse --verify "${tag_object}^{commit}" 2>/dev/null) ||
    fail "Tag $tag does not resolve to a commit."
tree=$(git_tag rev-parse --verify "${commit}^{tree}" 2>/dev/null) ||
    fail 'Tagged commit tree is unavailable. Fetch the tag and its objects again.'
if [[ -n $expected && $expected != "$commit" ]]; then
    fail "Expected commit does not match resolved commit $commit for $tag."
fi
launcher_head=$(git_tag rev-parse --verify HEAD 2>/dev/null) || launcher_head=unborn
log "Resolved tag object $tag_object commit $commit tree $tree launcher HEAD $launcher_head"

python=${PYTHON_BIN:-python3}
python=$(command -v "$python") ||
    fail 'Missing Python. Set PYTHON_BIN to the prepared Python 3.12 interpreter.'
case "$python" in
    /*) ;;
    *) python="$PWD/$python" ;;
esac

source_dir=$(mktemp -d "$output/.tagged-source.XXXXXX") || fail 'Cannot create temporary source directory.'
git_tree=$(mktemp "$output/.git-tree.XXXXXX") || fail 'Cannot create temporary source index.'
if ! git_tag archive --format=tar "$commit" 2>/dev/null | tar -xf - -C "$source_dir" 2>/dev/null; then
    fail 'Cannot materialize the tagged commit. Check available disk space and Git objects.'
fi
driver=build/release_build.py
if [[ ! -f "$source_dir/$driver" || -L "$source_dir/$driver" ]]; then
    fail "Tagged source is missing regular file $driver. Select a release with the evaluator tooling."
fi
# Verify the driver bytes before executing, even if git archive applied export attributes.
driver_blob=$(git_tag rev-parse --verify "$commit:$driver" 2>/dev/null) ||
    fail 'Tagged build driver object is missing.'
archived_blob=$(git_tag hash-object --no-filters "$source_dir/$driver" 2>/dev/null) ||
    fail 'Cannot hash the archived build driver.'
[[ $archived_blob == "$driver_blob" ]] || fail 'Archived driver differs from the committed blob.'
git_tag ls-tree -rz "$commit" > "$git_tree" || fail 'Cannot enumerate committed source.'
if ! "$python" -I -c 'import sys; assert sys.version_info >= (3, 12); import duckdb, pymysql' >/dev/null 2>&1; then
    fail 'Use Python 3.12 or newer and install the tagged reporting/requirements.txt in that environment.'
fi
cd -- "$source_dir"
"$python" -I "$driver" "$tag" "$tag_object" "$commit" "$tree" "$launcher_head" "$output" "$git_tree" &
driver_pid=$!
wait "$driver_pid"
