"""Import an SQLite database of this application (e.g. a local ``db.sqlite3``) into the configured database.

Records keep their IDs and timestamps, so importing again updates them instead of creating duplicates.
Users are matched by e-mail; new users keep their password, existing users keep theirs.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from booking.services.data_import import DataImportError, read_sqlite

from .import_mssql_backup import run_import


class Command(BaseCommand):
    help = "Import an SQLite database of this application into this site's database."

    def add_arguments(self, parser):
        parser.add_argument("database", type=Path, help="Path to the .sqlite3 file")
        parser.add_argument("--dry-run", action="store_true", help="Show what would be imported without saving")

    def handle(self, *args, database, dry_run, **options):
        if not database.is_file():
            raise CommandError(f"File not found: {database}")
        source = database.resolve()
        target = settings.DATABASES["default"]
        if target["ENGINE"].endswith("sqlite3") and Path(target["NAME"]).resolve() == source:
            raise CommandError("The file is the database this site uses")
        self.stdout.write(f"Target database: {target['NAME']}")
        try:
            tables = read_sqlite(source)
        except DataImportError as exc:
            raise CommandError(str(exc))
        run_import(self, tables, dry_run)
