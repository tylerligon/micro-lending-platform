"""Build the selected release. Run through evaluate_release.sh."""
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
from uuid import uuid4

import duckdb  # Pinned by reporting/requirements.txt in the selected release.
import pymysql


MANIFEST = "database/manifest.txt"
CREATE_ODS = "database/00_create_database.sql"
SCHEMA = "database/schema.sql"
ENVIRONMENT = "tests/sql/environment.sql"
REGISTRY = "build/release_registry.sql"
OBJECT_REGISTRY = "build/object_version_registry.sql"
OBJECT_VERSIONS = "build/object_versions.py"
REPORT_SQL = "database/quarterly_reporting.sql"
QUARTERLY_SOURCE = "database/02_programmability/013_quarterly_source.sql"
FIXTURE = "database/04_seed/020_midterm_sample_data.sql"
CONSOLE_GRANTS = "database/entitlements_console_grants.sql"
QUARTERLY_GRANTS = "database/quarterly_grants.sql"
REPAYMENT_GRANTS = "database/repayment_grants.sql"
TEMPORAL_GRANTS = "database/temporal_reader_grants.sql"
# Each milestone opts into its own committed grants. The historical evaluator
# tests also run this driver with a pre-service manifest.
SERVICE_GRANTS = {
    "032_assessment.sql": ("assessment_grants.sql", ("assessment_worker",)),
    "036_credit_workflow.sql": ("credit_workflow_grants.sql", ("credit_gateway",)),
    "037_borrower_intake.sql": ("borrower_intake_grants.sql", ("borrower_gateway", "assessment_worker")),
    "038_review_queue.sql": ("review_queue_grants.sql", ("credit_gateway",)),
    "039_lender_marketplace.sql": ("lender_marketplace_grants.sql", ("credit_gateway",)),
    "054_delinquency.sql": ("delinquency_worker_grants.sql", ("delinquency_worker",)),
    "057_repayment_form_metadata.sql": ("repayment_form_grants.sql", ("repayment_form_admin",)),
}
LENDING_GRANTS = "database/lending_service_grants.sql"
EXPIRY_GRANTS = "database/funding_expiry_grants.sql"
DELEGATION_SQL = "database/02_programmability/060_delegated_identity.sql"
DELEGATION_GRANTS = "database/delegation_maintenance_grants.sql"
DELEGATION_SIGNERS = ("console_operator", "borrower_gateway", "credit_gateway", "repay_gateway", "repayment_form_admin")
CREDIT_RUNTIME_GRANTS = {"credit_workflow_grants.sql", "review_queue_grants.sql", "lender_marketplace_grants.sql"}

LOADER = "reporting/load_quarterly.py"
REQUIREMENTS = "reporting/requirements.txt"
VALIDATION = "database/05_validation/010_object_validation.sql"
ODS = "micro_lending_midterm_demo"
REPORT = "micro_lending_reporting"
TARGETS = (ODS, REPORT, "build_admin")
ACCOUNTS = ("console_operator", "quarterly_extract", "quarterly_publish",
            "quarterly_admin", "quarterly_auditor")
FIXTURE_ROWS = {
    "Role": 4, "User": 7, "UserRole": 8, "BorrowerProfile": 3, "LoanRequest": 6,
    "RequestEvaluation": 13, "OperationReceipt": 9, "FundingCommitment": 5,
    "Loan": 2, "Installment": 6, "Repayment": 4, "RepaymentAllocation": 5,
    "OversightNote": 2, "AuditEvent": 61, "AuditChange": 208,
}
# Independently calculated from the August activations and September/October repayments
# in the historical seed. The row order is the loader's quarter order.
QUARTERS = ("2026-Q1", "2026-Q2", "2026-Q3", "2026-Q4")
TOTALS = [(QUARTERS[0], 0, 0, 0), (QUARTERS[1], 0, 0, 0),
          (QUARTERS[2], 2, 150000, 30000), (QUARTERS[3], 0, 0, 45000)]


class BuildError(Exception):
    """An operator-safe diagnostic."""


class BuildInterrupted(BuildError):
    """An operator signal stopped the build."""

    def __init__(self, signum):
        self.signum = signum
        super().__init__(f"Interrupted by {signal.Signals(signum).name}. Inspect any partial DDL before retrying.")


def interrupt(signum, _frame):
    # The shell may forward a signal that also reached this process directly.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise BuildInterrupted(signum)


def require(condition, diagnostic):
    if not condition:
        raise BuildError(diagnostic)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def sql_text(value):
    # Hex encoding keeps control characters and SQL modes out of string escaping.
    return "CONVERT(0x" + value.encode("utf-8").hex() + " USING utf8mb4)" if value else "''"


def sql_time(value):
    return sql_text(value.removesuffix("+00:00").replace("T", " "))


def sql_error(result):
    match = re.search(r"^ERROR (\d+) \(([A-Z0-9]{5})\)(?: at line (\d+))?:",
                      result.stderr, re.MULTILINE)
    if not match:
        return f"MySQL client exited {result.returncode}. Check the client and private login path."
    code, state, line = match.groups()
    hint = {
        "1007": "The schema already exists. Use an isolated empty MySQL instance.",
        "1045": "Check installer authentication and the saved login path.",
        "1064": "Check the SQL syntax in the tagged script at the reported line.",
        "1142": "Check the installer or runtime grants for this stage.",
        "1396": "Check whether the required local service account already exists.",
        "1644": "The tagged SQL rejected a validation or invariant.",
        "2002": "Check that the dedicated socket is accepting MySQL connections.",
        "3819": "The statement violated a CHECK constraint. Inspect the indicated script.",
    }.get(code, "Look up the MySQL error code and inspect the indicated tagged script.")
    location = f", line {line}" if line else ""
    return f"MySQL ERROR {code} ({state}){location}. {hint}"


class Release:
    def __init__(self, tag, tag_object, commit, tree, launcher_head, output, git_tree):
        self.output = Path(output)
        self.warehouse = self.output / "warehouse.duckdb"
        self.started = now()
        self.run_id = uuid4().hex
        self.provenance = {"tag": tag, "tag_object": tag_object, "commit": commit,
                           "tree": tree, "launcher_head": launcher_head}
        self.versions = {}
        self.steps = []
        self.sources = {}
        self.evidence = {}
        self.recording = False
        self.credentials = {account: secrets.token_urlsafe(30) for account in ACCOUNTS}
        self.git_blobs = {}
        for record in Path(git_tree).read_bytes().split(b"\0"):
            if record:
                header, path = record.split(b"\t", 1)
                mode, kind, digest = header.decode("ascii").split()
                if kind == "blob" and mode in ("100644", "100755"):
                    self.git_blobs[os.fsdecode(path)] = digest

    def log(self, message):
        line = f"{now()} {message}"
        with (self.output / "build.log").open("a") as log:
            print(line, file=log)
        print(line, flush=True)

    def audit(self, event, **details):
        entry = {"build_id": self.run_id, "time": now(), "event": event, **details}
        # A synced start identifies the last attempted stage even if no handler can run.
        with (self.output / "build-audit.jsonl").open("a", encoding="utf-8") as journal:
            print(json.dumps(entry), file=journal)
            journal.flush()
            os.fsync(journal.fileno())

    def write_json(self, filename, value):
        target = self.output / filename
        temporary = target.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as file:
            print(json.dumps(value, indent=2), file=file)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(target)

    def source(self, name):
        path = Path(name)
        digest = self.git_blobs.get(name)
        require(digest and path.is_file() and not path.is_symlink(),
                f"Missing regular tagged file {name}. Check the release and manifest.")
        data = path.read_bytes()
        algorithm = "sha1" if len(digest) == 40 else "sha256"
        blob = hashlib.new(algorithm, f"blob {len(data)}\0".encode() + data).hexdigest()
        require(digest == blob, f"Archived file differs from the tagged Git blob: {name}.")
        self.sources[name] = {"git_blob": digest, "sha256": hashlib.sha256(data).hexdigest()}
        return data.decode("utf-8")

    def sql(self, script, database=None):
        options = self.mysql + ([database] if database else [])
        result = subprocess.run(options, input=script, capture_output=True, text=True, timeout=120,
                                encoding="utf-8", errors="replace")
        if result.returncode:
            raise BuildError(sql_error(result))
        return result.stdout.rstrip("\n")

    def apply(self, name, database=None):
        return self.sql(Path(name).read_text(encoding="utf-8"), database)

    def insert_step(self, step):
        name = sql_text(step["name"])
        digest = "0x" + step["sha256"] if step["sha256"] else "NULL"
        error = sql_text(step["error"]) if step["error"] else "NULL"
        self.sql("INSERT INTO build_admin.BuildStep VALUES "
                 f"(0x{self.run_id},{step['number']},{name},{digest},"
                 f"{sql_time(step['started'])},{sql_time(step['finished'])},"
                 f"'{step['outcome']}',{error});")

    def stage(self, name, action, *args):
        number = len(self.steps) + 1
        started = now()
        self.audit("stage-started", number=number, name=name,
                   sha256=self.sources.get(name, {}).get("sha256"))
        self.log(f"START {name}")
        error = stopped = None
        try:
            value = action(*args)
        except BuildInterrupted as exc:
            error, stopped = str(exc), exc
        except BuildError as exc:
            error = str(exc)
        except subprocess.TimeoutExpired:
            error = "Command timed out. Inspect the isolated server and the tagged step."
        except pymysql.MySQLError as exc:
            code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else "unknown"
            error = f"MySQL service error {code}. Check the socket and scoped grants for this step."
        except Exception as exc:
            error = f"{type(exc).__name__}. Check the tagged step, output permissions and available disk space."
        entry = {"number": number, "name": name,
                 "sha256": self.sources.get(name, {}).get("sha256"),
                 "started": started, "finished": now(),
                 "outcome": "failed" if error else "passed", "error": error}
        self.steps.append(entry)
        self.audit("stage-finished", **entry)
        self.log(f"FAIL {name}: {error}" if error else f"PASS {name}")
        if self.recording:
            try:
                self.insert_step(entry)
            except BuildInterrupted:
                raise
            except (BuildError, subprocess.TimeoutExpired) as exc:
                self.audit("registry-write-failed", number=number, name=name)
                self.log(f"FAIL build registry step write for {name}. Inspect the file audit.")
                if not error:
                    raise BuildError("The registry could not record the completed step.") from exc
        if stopped:
            raise stopped
        if error:
            raise BuildError(error)
        return value

    def preflight_sources(self):
        contents = self.source(MANIFEST)
        lines = [line.strip() for line in contents.splitlines() if line.strip()]
        manifest = [line for line in lines if not line.startswith("#")]
        seed_marker = "# " + FIXTURE
        require(lines.count(seed_marker) == 1,
                "Canonical manifest must have one commented evaluator fixture marker.")
        seed_after = sum(not line.startswith("#") for line in lines[:lines.index(seed_marker)])
        require(all(re.fullmatch(r"database/[A-Za-z0-9_/-]+\.sql", item)
                    and all(component not in ("", ".", "..") for component in item.split("/"))
                    for item in manifest), "Invalid SQL path in the canonical manifest.")
        require(len(set(manifest)) == len(manifest) and manifest[:2] == [CREATE_ODS, SCHEMA],
                "Manifest must begin with the canonical database creation and schema, without duplicate files.")
        install = [item for item in manifest if not item.startswith("database/05_validation/")]
        validation = manifest[len(install):]
        require(manifest == install + validation and VALIDATION in validation and FIXTURE not in install,
                "Manifest must end with validation SQL and keep the separately guarded sample seed optional.")
        require({"database/04_seed/010_reference_data.sql", "database/04_seed/015_permissions.sql",
                 "database/04_seed/016_request_workflow.sql",
                 QUARTERLY_SOURCE} <= set(install),
                "Manifest omits required reference, permissions, workflow or quarterly source SQL.")
        require(install.index("database/04_seed/010_reference_data.sql")
                < install.index("database/04_seed/015_permissions.sql")
                < install.index("database/04_seed/016_request_workflow.sql"),
                "Manifest must install reference data before permissions and workflow reference data.")
        # Older manifests pointed to the optional fixture after the validation block.
        # For that form, seed immediately before validation. An inline marker sets the
        # exact boundary for subsequent install steps such as temporal capture.
        seed_after = min(seed_after, len(install))
        require(seed_after > install.index("database/04_seed/016_request_workflow.sql"),
                "The evaluator fixture marker must follow reference, permission and workflow seeds.")
        before_fixture, after_fixture = install[:seed_after], install[seed_after:]
        self.additional_grants = {}
        self.delegation = DELEGATION_SQL in install
        if self.delegation:
            self.additional_grants[DELEGATION_GRANTS] = ODS
            self.credentials["identity_pruner"] = secrets.token_urlsafe(30)
        if "database/02_programmability/035_repayments.sql" in install:
            self.additional_grants[REPAYMENT_GRANTS] = "micro_lending_dev"
            self.credentials["repay_gateway"] = secrets.token_urlsafe(30)
        if "database/02_programmability/052_temporal_reads.sql" in install:
            self.additional_grants[TEMPORAL_GRANTS] = "micro_lending_midterm_test"
            for reader in ("ta_admin", "ta_auditor"):
                self.credentials[reader] = secrets.token_urlsafe(30)
        for routine, (grants, accounts) in SERVICE_GRANTS.items():
            if f"database/02_programmability/{routine}" in install:
                self.additional_grants[f"database/{grants}"] = "micro_lending_dev" if grants == "assessment_grants.sql" else ODS
                for account in accounts:
                    if account not in self.credentials:
                        self.credentials[account] = secrets.token_urlsafe(30)
        if "database/02_programmability/055_oversight_notes.sql" in install:
            self.additional_grants[LENDING_GRANTS] = ODS
        if "database/02_programmability/036_credit_workflow.sql" in install:
            self.additional_grants[EXPIRY_GRANTS] = ODS
            self.credentials["funding_expiry_worker"] = secrets.token_urlsafe(30)
        extras = (ENVIRONMENT, REGISTRY, REPORT_SQL, FIXTURE, CONSOLE_GRANTS, QUARTERLY_GRANTS,
                  LOADER, "app/ods_snapshot.py", REQUIREMENTS, "build/evaluate_release.sh",
                  "build/release_build.py", OBJECT_REGISTRY, OBJECT_VERSIONS)
        for name in (*manifest, *extras, *self.additional_grants):
            self.source(name)
        self.ods_create = Path(CREATE_ODS).read_text().replace(
            "CREATE DATABASE micro_lending_dev\n", f"CREATE DATABASE {ODS}\n", 1)
        require(f"CREATE DATABASE {ODS}\n" in self.ods_create,
                "Canonical creation SQL no longer matches the evaluator schema-name substitution.")
        self.write_json("source-register.json", {**self.provenance, "manifest": manifest,
                                               "ods_install": before_fixture + [FIXTURE] + after_fixture,
                                               "files": self.sources})
        return before_fixture, after_fixture, validation

    def preflight_tools(self):
        require(sys.version_info >= (3, 12), "Use Python 3.12 or newer in the prepared release environment.")
        socket = os.environ.get("MYSQL_UNIX_SOCKET", "")
        login = os.environ.get("MYSQL_LOGIN_PATH", "")
        require(socket.startswith("/") and bool(re.fullmatch(r"[A-Za-z0-9_.-]+", login)),
                "Set an absolute MYSQL_UNIX_SOCKET and a private MYSQL_LOGIN_PATH.")
        require(Path(socket).exists() and stat.S_ISSOCK(Path(socket).stat().st_mode),
                "MYSQL_UNIX_SOCKET does not name an existing socket. Start the dedicated MySQL instance.")
        binary = shutil.which(os.environ.get("MYSQL_BIN", "mysql"))
        require(binary, "Missing mysql client. Set MYSQL_BIN to the MySQL 8 client executable.")
        self.socket = socket
        self.mysql = [binary, "--no-defaults", f"--login-path={login}", "--protocol=SOCKET",
                      f"--socket={socket}", "--connect-timeout=5", "--local-infile=0",
                      "--binary-mode", "--batch", "--raw", "--skip-column-names"]
        # The release carries pinned direct dependencies. Compare installed distribution versions.
        self.versions["python"] = platform.python_version()
        for requirement in Path(REQUIREMENTS).read_text().splitlines():
            if not requirement.strip() or requirement.lstrip().startswith("#"):
                continue
            name, sep, expected = requirement.strip().partition("==")
            require(sep and re.fullmatch(r"[A-Za-z0-9_-]+", name)
                    and re.fullmatch(r"[0-9][A-Za-z0-9.+-]*", expected),
                    "Tagged reporting requirements must contain exact direct dependency pins.")
            try:
                version = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                version = None
            require(version == expected,
                    f"Install the tagged reporting requirements in PYTHON_BIN ({name} {expected} required).")
            self.versions[name] = version
        client = subprocess.run([binary, "--no-defaults", "--version"], capture_output=True,
                                text=True, timeout=10, check=False)
        match = re.search(r"\bVer ([0-9]+\.[0-9]+\.[0-9]+)", client.stdout)
        require(client.returncode == 0 and match and match[1].startswith("8.")
                and "MariaDB" not in client.stdout, "Use the MySQL 8 client executable.")
        self.versions["mysql_client"] = match[1]

    def preflight_mysql(self):
        values = self.sql("SELECT VERSION(), @@server_uuid, @@read_only, @@super_read_only, "
                          "@@foreign_key_checks, @@unique_checks;").split("\t")
        version, self.server_uuid, *flags = values
        require(re.fullmatch(r"8\.[0-9]+\.[0-9]+[A-Za-z0-9._+-]*", version),
                "Use an Oracle MySQL 8 server with enforced CHECK constraints.")
        if version.startswith("8.0."):
            require(int(re.match(r"8\.0\.(\d+)", version)[1]) >= 16, "Use MySQL 8.0.16 or newer.")
        require(flags == ["0", "0", "1", "1"],
                "The target must be writable with foreign-key and unique checks enabled.")
        self.versions["mysql_server"] = version
        names = ",".join(sql_text(name) for name in TARGETS)
        existing = self.sql(f"SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME IN ({names})")
        require(not existing, "Existing target schema detected (ODS, reporting, or build_admin). Use a fresh server.")
        accounts = ",".join(sql_text(name) for name in self.credentials)
        existing = self.sql(f"SELECT User FROM mysql.user WHERE Host='localhost' AND User IN ({accounts})")
        require(not existing, "Existing release service account detected. Use a fresh server.")
        self.log(f"Ready: MySQL {version}; target schemas and localhost accounts are absent")

    def verify_environment(self):
        lines = self.apply(ENVIRONMENT, ODS).splitlines()
        require(lines == [f"{self.versions['mysql_server']}\t{ODS}", "0", "12.34"],
                "Environment smoke did not verify rollback and committed DECIMAL values.")

    def register_start(self):
        environment = sql_text(json.dumps({**self.provenance, "versions": self.versions,
                                           "server_uuid": self.server_uuid, "source": "tagged blobs"}))
        self.sql("INSERT INTO build_admin.BuildRun VALUES "
                 f"(0x{self.run_id},{sql_text(self.provenance['tag'])},"
                 f"{sql_text(self.provenance['commit'])},{sql_text(ODS)},{sql_time(self.started)},"
                 f"NULL,'running',JSON_SET({environment},'$.installer_account',USER()));")
        self.recording = True
        for step in self.steps:
            self.insert_step(step)

    def create_accounts(self):
        users = ",\n".join(f"'{account}'@'localhost' IDENTIFIED BY '{password}'"
                           for account, password in self.credentials.items())
        self.sql(f"CREATE USER {users};")
        self.write_json("private-service-credentials.json", self.credentials)
        if self.delegation:
            signing_keys = {account: secrets.token_hex(32) for account in DELEGATION_SIGNERS}
            signers = ",\n".join(f"('{account}@localhost',UNHEX('{key}'))" for account, key in signing_keys.items())
            self.sql(f"INSERT INTO DelegationSigner VALUES {signers};", ODS)
            self.write_json("private-delegation-keys.json", signing_keys)

    def load(self):
        load_env = {**os.environ, "ENTITLEMENTS_DATABASE": ODS,
                    "ODS_USER": "quarterly_extract", "ODS_PASSWORD": self.credentials["quarterly_extract"],
                    "REPORT_USER": "quarterly_publish", "REPORT_PASSWORD": self.credentials["quarterly_publish"]}
        result = subprocess.run([sys.executable, "-I", LOADER, "--warehouse", str(self.warehouse),
                                 "--quarters", *QUARTERS], env=load_env, text=True, capture_output=True,
                                timeout=120)
        require(result.returncode == 0,
                "Quarterly loader stopped. Check MySQL extract/publish grants, ODS facts and private DuckDB state.")

    def canonical_validation(self, name):
        result = self.apply(name, ODS)
        require(not any(re.match(r"^(?:FAIL(?:ED)?|ERROR)\b", line, re.IGNORECASE)
                        for line in result.splitlines()),
                "Tagged SQL validation reported a failure. Inspect the tagged validation script.")

    def verify_ods(self):
        row_sql = " UNION ALL ".join(f"SELECT '{table}', COUNT(*) FROM `{table}`" for table in FIXTURE_ROWS)
        actual = {name: int(count) for name, count in
                  (line.split("\t") for line in self.sql(row_sql, ODS).splitlines())}
        require(actual == FIXTURE_ROWS, "Historical fixture row counts differ. Check the tagged seed.")
        roles = self.sql("SELECT RoleCode FROM Role ORDER BY RoleCode", ODS).splitlines()
        require(roles == ["Administrator", "Auditor", "Borrower", "Lender"], "Seeded Role codes differ.")
        census = self.sql("""
            SELECT
              (SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'),
              (SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN
                 (SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE')),
              (SELECT COUNT(*) FROM information_schema.REFERENTIAL_CONSTRAINTS WHERE CONSTRAINT_SCHEMA=DATABASE()),
              (SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS WHERE CONSTRAINT_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK'),
              (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_TYPE='PROCEDURE'),
              (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_TYPE='FUNCTION'),
              (SELECT COUNT(*) FROM information_schema.VIEWS WHERE TABLE_SCHEMA=DATABASE()),
              (SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE());
        """, ODS)
        labels = ("tables", "columns", "foreign_keys", "checks", "procedures", "functions", "views", "triggers")
        self.evidence["ods_census"] = dict(zip(labels, map(int, census.split("\t")), strict=True))
        self.evidence["fixture_rows"] = actual
        plan = json.loads(self.sql(
            "EXPLAIN FORMAT=JSON SELECT Amount FROM Repayment WHERE LoanID=501 AND RepaymentNumber=1", ODS))
        plan = plan["query_block"]["table"]
        require(plan["key"] == "PRIMARY" and plan["access_type"] == "const",
                "Repayment smoke did not use the expected primary-key lookup.")
        self.evidence["repayment_lookup"] = {"key": plan["key"], "access_type": plan["access_type"]}

    def service_query(self, account, database, statement, denied=False):
        with pymysql.connect(unix_socket=self.socket, user=account, password=self.credentials[account],
                             database=database, connect_timeout=5, read_timeout=20,
                             write_timeout=20) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT @@server_uuid")
            require(cursor.fetchone() == (self.server_uuid,), "Service connection reached a different MySQL instance.")
            try:
                cursor.execute(statement)
            except pymysql.MySQLError as exc:
                if denied and exc.args[0] in (1142, 1143):
                    return None
                raise
            require(not denied, "A scoped runtime account could read a private base table.")
            return cursor.fetchall()

    def verify_analytics(self):
        with duckdb.connect(str(self.warehouse), read_only=True) as warehouse:
            versions = warehouse.execute(
                "SELECT batch_id, source_cutoff, source_uuid, source_schema, published, "
                "activation_count, repayment_count FROM batches ORDER BY batch_seq").fetchall()
            require(len(versions) == 1, "Expected one verified warehouse batch.")
            batch, cutoff, source, schema, published, activations, repayments = versions[0]
            require((source, schema, published, activations, repayments) == (self.server_uuid, ODS, True, 2, 4),
                    "Warehouse source, publication state or fixture fact counts differ.")
            totals = warehouse.execute("SELECT quarter, activated_count, funded_principal_cents, "
                                       "repaid_principal_cents FROM batch_quarters ORDER BY quarter").fetchall()
            require(totals == TOTALS, "Warehouse totals differ from the hand-calculated historical fixture.")
            self.versions["warehouse_engine"] = warehouse.execute("SELECT version()").fetchone()[0]
        statement = ("SELECT quarter, activated_count, funded_principal_cents, repaid_principal_cents, "
                     "batch_id, source_cutoff FROM PublishedQuarterly ORDER BY quarter")
        expected = [(*total, batch, cutoff) for total in TOTALS]
        for account in ("quarterly_admin", "quarterly_auditor"):
            actual = self.service_query(account, REPORT, statement)
            require(list(actual) == expected, f"Published rows did not reconcile for {account}.")
            self.service_query(account, REPORT, "SELECT 1 FROM QuarterlyTotals LIMIT 1", denied=True)
        if self.delegation:
            self.service_query("console_operator", ODS, "SELECT 1 FROM Role LIMIT 1", denied=True)
            result = self.service_query("console_operator", ODS, "CALL sp_auth_lookup('tagged-build-probe')")
            require(result == (), "Console authentication returned an unexpected fixture.")
        else:
            roles = self.service_query("console_operator", ODS, "SELECT COUNT(*) FROM Role")
            require(roles == ((4,),), "Scoped console account could not read Role metadata.")
        self.service_query("console_operator", ODS, "SELECT 1 FROM `User` LIMIT 1", denied=True)
        self.evidence["publication"] = {"batch_id": batch, "source_cutoff_utc": cutoff.isoformat() + "Z",
                                        "warehouse_facts": [activations, repayments],
                                        "quarters": TOTALS, "verified_readers": ["quarterly_admin", "quarterly_auditor"]}

    def stamp_stores(self):
        commit = sql_text(self.provenance["commit"])
        stores = ((ODS, self.versions["mysql_server"]), (REPORT, self.versions["mysql_server"]),
                  (self.warehouse.name, self.versions["warehouse_engine"]))
        values = ",".join(f"(0x{self.run_id},{sql_text(store)},{sql_text(version)},{commit},UTC_TIMESTAMP(6))"
                          for store, version in stores)
        self.sql(f"INSERT INTO build_admin.StoreVersion VALUES {values};")

    def stamp_objects(self):
        snapshot = self.output / "object-versions.json"
        result = subprocess.run(
            [sys.executable, "-I", OBJECT_VERSIONS, self.run_id, self.provenance["commit"],
             str(self.warehouse), str(snapshot)],
            capture_output=True, text=True, timeout=60)
        require(result.returncode == 0, "Installed object definitions could not be verified and registered.")
        self.evidence["object_versions"] = len(json.loads(snapshot.read_text())["objects"])

    def build(self):
        before_fixture, after_fixture, validation = self.stage(MANIFEST, self.preflight_sources)
        self.stage("preflight/tools-and-config", self.preflight_tools)
        self.stage("preflight/mysql-and-empty-targets", self.preflight_mysql)
        self.stage(CREATE_ODS, self.sql, self.ods_create)
        self.stage(REGISTRY, self.apply, REGISTRY)
        self.stage("register/build-run", self.register_start)
        self.stage(ENVIRONMENT, self.verify_environment)
        for name in before_fixture[1:]:
            self.stage(name, self.apply, name, ODS)
        self.stage(FIXTURE, self.apply, FIXTURE, ODS)
        for name in after_fixture:
            self.stage(name, self.apply, name, ODS)
        self.stage(REPORT_SQL, self.apply, REPORT_SQL)
        self.stage("provision/local-service-accounts", self.create_accounts)
        self.stage(CONSOLE_GRANTS, self.apply, CONSOLE_GRANTS)
        quarterly_sql = Path(QUARTERLY_GRANTS).read_text().replace("micro_lending_dev.", ODS + ".")
        self.stage(QUARTERLY_GRANTS, self.sql, quarterly_sql)
        for name, schema in self.additional_grants.items():
            grant_sql = Path(name).read_text().replace(schema, ODS)
            if Path(name).name in CREDIT_RUNTIME_GRANTS:
                grant_sql = grant_sql.replace("'console_operator'", "'credit_gateway'")
            self.stage(name, self.sql, grant_sql)
        for name in validation:
            self.stage(name, self.canonical_validation, name)
        self.stage("validate/ods-fixture-and-key-lookup", self.verify_ods)
        self.stage(LOADER, self.load)
        self.stage("validate/warehouse-and-report-readers", self.verify_analytics)
        self.stage("register/verified-object-versions", self.stamp_objects)
        self.stage("register/verified-store-versions", self.stamp_stores)

    def run(self):
        outcome = "failed"
        stop_signal = None
        self.audit("run-started", **self.provenance)
        try:
            self.build()
            outcome = "passed"
        except BuildInterrupted as exc:
            stop_signal = exc.signum
            self.log(f"BUILD INTERRUPTED. {exc}")
        except (BuildError, subprocess.TimeoutExpired):
            self.log("BUILD FAILED. Repair the reported stage, then retry on fresh targets and a new output path.")
        finally:
            finished = now()
            if self.recording:
                try:
                    self.sql(f"UPDATE build_admin.BuildRun SET Outcome='{outcome}', FinishedAt={sql_time(finished)} "
                             f"WHERE BuildRunID=0x{self.run_id};")
                except (BuildError, subprocess.TimeoutExpired) as exc:
                    outcome = "failed"
                    if isinstance(exc, BuildInterrupted):
                        stop_signal = exc.signum
                    self.audit("registry-finalization-failed")
                    self.log("FAIL build registry finalization. File evidence is authoritative for this run.")
            self.audit("run-finished", outcome=outcome,
                       signal=signal.Signals(stop_signal).name if stop_signal else None)
            self.write_json("build-record.json", {**self.provenance, "build_id": self.run_id,
                                                 "outcome": outcome, "started": self.started,
                                                 "finished": finished, "versions": self.versions,
                                                 "steps": self.steps, "validation": self.evidence})
        if outcome == "passed":
            self.log(f"BUILD PASSED {self.provenance['tag']} {self.provenance['commit']} ({self.run_id})")
        return 128 + stop_signal if stop_signal else int(outcome != "passed")


if __name__ == "__main__":
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    sys.exit(Release(*sys.argv[1:]).run())
