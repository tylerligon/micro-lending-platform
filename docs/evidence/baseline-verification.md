# Baseline verification

Verified November 30, 2026 (America/New_York) on Apple Silicon (`arm64`), macOS 15.6.1 (24G90), with Git 2.51.0. Commands below ran from the `micro-lending-platform` repository root.

## Checkout and remote

```sh
git --version
git status --short --branch
git rev-parse --show-toplevel HEAD
git rev-parse refs/remotes/origin/main
git remote -v
GIT_TERMINAL_PROMPT=0 git ls-remote --exit-code origin refs/heads/main
```

The working tree was clean at the start. Local `main` and the local `origin/main` ref both resolved to `0e5679bf206367e19c4a519204e483129d113948` (`Simplify follow-up response introduction`). The configured fetch and push URL was `https://github.com/tylerligon/micro-lending-platform.git`. `git ls-remote` exited 128 with `Could not resolve host: github.com`. A live GitHub comparison of that SHA against remote `main` returned `identical`, zero commits ahead and zero behind. [GitHub comparison](https://github.com/tylerligon/micro-lending-platform/compare/0e5679bf206367e19c4a519204e483129d113948...main)

## Results from this checkout

```sh
for candidate in /usr/bin/python3 /opt/homebrew/Caskroom/miniconda/base/bin/python3; do
  "$candidate" -c 'import hashlib, platform, ssl, sys; print(sys.executable, platform.python_version(), ssl.OPENSSL_VERSION, "scrypt=" + str(hasattr(hashlib, "scrypt")))'
done

export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest discover -s tests/entitlements -v
python3 docs/diagrams/tools/validate_erd.py

verification_python=/opt/homebrew/Caskroom/miniconda/base/bin/python3
"$verification_python" -m unittest discover -s tests/entitlements -v
"$verification_python" docs/diagrams/tools/validate_erd.py
```

| Check | Interpreter | Observed result |
| --- | --- | --- |
| Console unit tests with `python3` from `PATH` | Apple Command Line Tools Python 3.9.6, LibreSSL 2.8.3, `scrypt=False` | Exit 1. Nine tests ran, eight passed, and `test_passwords_and_placeholder_rejection` errored with `AttributeError: module 'hashlib' has no attribute 'scrypt'` in `app/security.py:14`. |
| Console unit tests with `verification_python` | Miniconda Python 3.13.5, OpenSSL 3.0.17, `scrypt=True` | Exit 0. All nine tests passed, including the password test. |
| ERD validator | Both interpreters | Exit 0 on both runs. 5,023 design assertions including 57 targeted audit-contract regression cases. It verified 15 entities, 114 attributes, 27 foreign keys, and source agreement for three ERD SVGs and two application SVGs. |

**First reproducibility issue.** The README at the verified SHA starts with a bare `python3` command and omits the console's `hashlib.scrypt` prerequisite. The default interpreter on this host lacks that API. The explicit Miniconda interpreter above reproduced the nine-test pass without any code changes. [README at the verified SHA](https://github.com/tylerligon/micro-lending-platform/blob/0e5679bf206367e19c4a519204e483129d113948/README.md#validation) · [Password implementation](../../app/security.py#L12)

The ERD result matches the 5,023 assertions and 57 targeted regressions recorded in the README at the verified SHA. The validator covers the original 15-entity lending design, its fixtures and its diagram exports. Runtime coverage for the 20-table implementation depends on the MySQL suite. [ERD scope](../ERD.md)

### Disposable MySQL integration

```sh
command -v mysql mysqld
for candidate in /usr/local/mysql/bin/mysql /usr/local/mysql/bin/mysqld \
                 /opt/homebrew/bin/mysql /opt/homebrew/bin/mysqld \
                 /usr/local/bin/mysql /usr/local/bin/mysqld; do
  test -x "$candidate" || printf '%s unavailable\n' "$candidate"
done
docker version --format '{{.Client.Version}} {{.Server.Version}}'

env -u MYSQLD_BIN -u MYSQL_CLIENT_BIN -u OBSERVABILITY_REPORT \
  PYTHONDONTWRITEBYTECODE=1 python3 tests/entitlements/integration.py
env -u MYSQLD_BIN -u MYSQL_CLIENT_BIN -u OBSERVABILITY_REPORT \
  PYTHONDONTWRITEBYTECODE=1 "$verification_python" tests/entitlements/integration.py
```

Neither `mysql` nor `mysqld` was on `PATH`, executable at the checked paths, or found in a file search under `/usr/local`, `/opt/homebrew`, `/Applications` and `/private/tmp`. `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` were unset. Docker CLI 28.3.3 was installed and could not connect to its daemon. Both launch attempts exited 1 at the prerequisite check with `Set MYSQLD_BIN and MYSQL_CLIENT_BIN to installed MySQL binaries`. No MySQL server or client version was measurable. The harness stopped before server initialization, so SQL, upgrade, HTTP, concurrency, runtime privilege and observability checks remain unverified on this host. [Integration entry point](../../tests/entitlements/integration.py)

## Previously recorded results

| Evidence | Recorded result |
| --- | --- |
| Table-driven workflow increment (`b00bbe1`) | Nine console unit tests and 5,023 design assertions, including 57 audit regression cases. The repository records a complete disposable MySQL 26.7.0 pass covering 45 midterm and 87 early-workflow checks, entitlement and workflow SQL, migration preservation, authenticated HTTP, concurrent edits, runtime privileges and observability. [README at the verified SHA](https://github.com/tylerligon/micro-lending-platform/blob/0e5679bf206367e19c4a519204e483129d113948/README.md#validation) · [Workflow validation](../Table_Driven_Workflows.md#validation-and-remaining-scaling-work) |
| Earlier administration increment (`189ed0f`) | The entitlement documentation records isolated MySQL 8.4.6 results for 45 midterm and 87 early-workflow checks, entitlement SQL, upgrade and HTTP checks. The checked-in observability capture also identifies its server as MySQL 8.4.6. [Entitlement evidence](../Entitlements.md#evidence-and-remaining-boundaries) · [Observability capture](observability-before-after.json) |
| Pre-fix post-interview audit | The audit recorded 5,042 design assertions on its snapshot and a MySQL 26.7.0 run that stopped at `tests/sql/midterm_demo.sql:45` during Draft editing with error 3854 (binary-to-`utf8mb4` conversion). The workflow increment documents the subsequent `fn_action_context` fix and successful rerun. [Post-interview audit](../Post_Interview_Audit.md#original-findings-and-subsequent-disposition) · [Workflow validation](../Table_Driven_Workflows.md#validation-and-remaining-scaling-work) |
