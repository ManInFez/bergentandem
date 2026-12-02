"""Import a SQL Server backup (.bak) from the old ASP.NET application into the Django database.

Only SQL Server can read .bak files, so the backup is restored into a temporary SQL Server Docker
container and its tables are copied into the configured database (SQLite by default). Records keep
their original IDs and timestamps, so running the import again updates them instead of creating
duplicates. Users are matched by e-mail; new users get no usable password and must use "Forgot password".

Requires Docker and ``pip install -r requirements-import.txt``.
"""

import secrets
import subprocess
import time
import uuid
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from booking.services.data_import import LEGACY_TABLES, REQUIRED_TABLES, DataImporter

DEFAULT_IMAGE = "mcr.microsoft.com/mssql/server:2022-latest"
BACKUP_PATH_IN_CONTAINER = "/var/opt/mssql/import.bak"
RESTORED_DB = "legacy_import"


class Command(BaseCommand):
    help = "Import a SQL Server backup (.bak) of the old ASP.NET application into this site's database."

    def add_arguments(self, parser):
        parser.add_argument("backup", type=Path, help="Path to the .bak file")
        parser.add_argument("--dry-run", action="store_true", help="Show what would be imported without saving")
        parser.add_argument("--image", default=DEFAULT_IMAGE, help=f"SQL Server Docker image (default {DEFAULT_IMAGE})")
        parser.add_argument("--keep-container", action="store_true", help="Do not remove the SQL Server container")

    def handle(self, *args, backup, dry_run, image, keep_container, **options):
        try:
            import pymssql  # noqa: F401
        except ImportError:
            raise CommandError("pymssql is missing; run: pip install -r requirements-import.txt")
        if not backup.is_file():
            raise CommandError(f"File not found: {backup}")

        self.stdout.write(f"Target database: {settings.DATABASES['default']['NAME']}")
        tables = self.read_backup(backup.resolve(), image, keep_container)
        run_import(self, tables, dry_run)

    # --- SQL Server in Docker ---------------------------------------------------------------------

    def docker(self, *args, check=True):
        try:
            result = subprocess.run(["docker", *args], capture_output=True, text=True)
        except FileNotFoundError:
            raise CommandError("Docker is required but was not found")
        if check and result.returncode != 0:
            raise CommandError(f"docker {args[0]} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def read_backup(self, backup, image, keep_container):
        name = f"tandem-mssql-import-{uuid.uuid4().hex[:8]}"
        password = secrets.token_urlsafe(16) + "Aa1!"
        self.stdout.write(f"Starting SQL Server container {name} (first run downloads the image)...")
        # Runs as root so SQL Server can read the copied backup file.
        self.docker(
            "run", "-d", "--name", name, "--user", "root", "-e", "ACCEPT_EULA=Y", "-e", "MSSQL_PID=Developer",
            "-e", f"MSSQL_SA_PASSWORD={password}", "-p", "127.0.0.1::1433", image,
        )
        try:
            port = self.docker("port", name, "1433/tcp").splitlines()[0].rsplit(":", 1)[1]
            self.docker("cp", str(backup), f"{name}:{BACKUP_PATH_IN_CONTAINER}")
            conn = self.wait_for_server(name, port, password)
            try:
                cursor = conn.cursor()
                self.stdout.write("Restoring backup...")
                self.restore(cursor)
                self.stdout.write("Reading tables...")
                return self.read_tables(cursor)
            finally:
                conn.close()
        finally:
            if keep_container:
                self.stdout.write(f"Container {name} kept (127.0.0.1:{port}, user sa, password {password}).")
            else:
                self.docker("rm", "-f", "-v", name, check=False)

    def wait_for_server(self, name, port, password, timeout=180):
        import pymssql

        deadline = time.monotonic() + timeout
        while True:
            try:
                return pymssql.connect(
                    server="127.0.0.1", port=port, user="sa", password=password, autocommit=True, as_dict=True,
                    login_timeout=5,
                )
            except pymssql.Error:
                if self.docker("inspect", "-f", "{{.State.Running}}", name) != "true":
                    logs = self.docker("logs", "--tail", "20", name, check=False)
                    raise CommandError(f"SQL Server container stopped:\n{logs}")
                if time.monotonic() > deadline:
                    raise CommandError("SQL Server did not start in time")
                time.sleep(2)

    def restore(self, cursor):
        import pymssql

        try:
            cursor.execute("RESTORE HEADERONLY FROM DISK = %s", (BACKUP_PATH_IN_CONTAINER,))
            positions = [row["Position"] for row in cursor.fetchall() if row["BackupType"] == 1]
            if not positions:
                raise CommandError("The file does not contain a full database backup")
            position = max(positions)
            cursor.execute(
                "RESTORE FILELISTONLY FROM DISK = %s WITH FILE = %d", (BACKUP_PATH_IN_CONTAINER, position)
            )
            moves, params = [], [BACKUP_PATH_IN_CONTAINER, position]
            for index, row in enumerate(cursor.fetchall()):
                moves.append("MOVE %s TO %s")
                params += [row["LogicalName"], f"/var/opt/mssql/data/{RESTORED_DB}_{index}"]
            cursor.execute(
                f"RESTORE DATABASE [{RESTORED_DB}] FROM DISK = %s WITH FILE = %d, {', '.join(moves)}, RECOVERY",
                tuple(params),
            )
            while cursor.nextset():
                pass
        except pymssql.Error as exc:
            raise CommandError(f"Could not restore the backup: {sql_error(exc)}")

    def read_tables(self, cursor):
        cursor.execute(f"SELECT TABLE_NAME FROM [{RESTORED_DB}].INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = 'dbo'")
        existing = {row["TABLE_NAME"].lower(): row["TABLE_NAME"] for row in cursor.fetchall()}
        tables = {}
        for key, candidates in LEGACY_TABLES.items():
            name = next((existing[c.lower()] for c in candidates if c.lower() in existing), None)
            if name is None:
                if key in REQUIRED_TABLES:
                    raise CommandError(f"Not a Tandem Booking database: table {candidates[0]} is missing")
                tables[key] = []
                continue
            cursor.execute(f"SELECT * FROM [{RESTORED_DB}].[dbo].[{name}]")
            tables[key] = cursor.fetchall()
        return tables


def run_import(command, tables, dry_run):
    """Import ``tables`` with ``DataImporter`` and print the result (shared with ``import_sqlite``)."""
    counts = DataImporter(warn=lambda message: command.stdout.write(command.style.WARNING(message))).run(tables, dry_run)
    if dry_run:
        command.stdout.write(command.style.WARNING("Dry run: nothing was saved."))
    for label, count in counts.items():
        command.stdout.write(
            f"{label}: {count['created']} created, {count['updated']} updated, {count['unchanged']} unchanged, "
            f"{count['skipped']} skipped"
        )
    if not dry_run:
        command.stdout.write(command.style.SUCCESS("Import finished."))


def sql_error(exc):
    args = exc.args
    if len(args) >= 2 and isinstance(args[1], bytes):
        return args[1].decode(errors="replace").split("DB-Lib error")[0].strip()
    return str(exc)
