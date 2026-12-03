# Tandem Booking (Django)

A Django rewrite of the ASP.NET Core tandem paragliding booking site in [`../src`](../src).

## Features

- **Public site**: bilingual (Norwegian/English) landing page, FAQ, and contact page. All text comes from
  `booking/content/<SITE_CONTENT>-<lang>.json`. The old `/NO/...` and `/EN/...` URLs still work, and the
  chosen language is saved in a cookie.
- **Booking wizard**: passengers and weights → calendar → contact details. For each day and time slot,
  the calendar checks whether enough free pilots can fly every passenger within their weight limits
  (bipartite matching). Each passenger gets their own booking, and the bookings are linked to a primary
  booking.
- **Fair pilot assignment**: picks a random pilot from those with the lowest priority, where priority =
  paid flights from 30 days before to 14 days after the date + 1000 × flights on the same day. Weight
  ranges and existing bookings are respected.
- **Pilots/admins**: overview, booking list/details/create/clone/edit/cancel/complete/reassign, booking
  history and messages to passengers, a per-time-slot availability calendar, an availability overview,
  reports, and user administration.
- **Notifications**: SMS through Nexmo/Vonage (with a delivery-report webhook at `/DeliveryReport/`) and
  e-mail through SMTP. When they are disabled, messages are logged instead.
- The Django admin at `/django-admin/` gives superusers raw access to the data.

Roles: anyone can register. An admin must then set **Tandem pilot** and/or **Admin** on the user (under
*Manage → Pilots → Edit*) before that user can see any bookings.

## Run with Docker

```bash
cp .env.example .env            # then edit the values
docker build -t tandem-django .
docker run -d --name tandem -p 8000:8000 --env-file .env -v tandem-data:/data tandem-django
```

Migrations run automatically on startup. If `DJANGO_SUPERUSER_EMAIL` and `DJANGO_SUPERUSER_PASSWORD` are set, an
initial admin user is created on first start.

Put the container behind a TLS-terminating reverse proxy in production. When testing over plain
`http://localhost`, set `DJANGO_SECURE_COOKIES=false` and `DJANGO_BEHIND_TLS_PROXY=false`, or login fails
("Origin checking failed").

## Database

- **Locally (default):** SQLite. Without `DATABASE_URL`, the database is `db.sqlite3` in this folder
  (`/data/db.sqlite3` in the Docker image, so keep `/data` on a volume), or the path in `SQLITE_PATH`.
- **Deployed:** PostgreSQL. Set `DATABASE_URL`, e.g. `postgres://user:password@db-host:5432/tandem`.
  On Cloud Run with Cloud SQL, add the instance to the service (`--add-cloudsql-instances
  PROJECT:REGION:INSTANCE`) and connect through its Unix socket:
  `postgres://user:password@%2Fcloudsql%2FPROJECT%3AREGION%3AINSTANCE/tandem`.
  Percent-encode special characters in the password, and preferably store the URL in Secret Manager.

`DB_CONN_MAX_AGE` (default 60 seconds) controls how long PostgreSQL connections are reused. To copy the data
from a local SQLite database to PostgreSQL, upload it under *Manage → Import data* (see below).

## Local development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export DJANGO_DEBUG=1
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
python manage.py test booking     # run the tests
```

## Importing data from the old SQL Server database

`import_mssql_backup` imports a SQL Server backup (`.bak`) of the old ASP.NET database into the configured
database (`db.sqlite3` by default, or `SQLITE_PATH`/`DATABASE_URL`). Only SQL Server can read `.bak` files, so
the command restores the backup in a temporary SQL Server Docker container, copies the data, and removes the
container again. It needs Docker and `pymssql`:

```bash
pip install -r requirements-import.txt
python manage.py migrate
python manage.py import_mssql_backup /path/to/backup.bak --dry-run   # show what would be imported
python manage.py import_mssql_backup /path/to/backup.bak
```

- Users, bookings, pilot assignments, booking history, pilot availability and sent SMS messages are imported
  with their original IDs and timestamps. Running the import again updates the records instead of creating
  duplicates. No SMS or e-mail is sent.
- Users are matched by e-mail. Imported users have no password and must use *Forgot password* (or an admin
  sets one with `python manage.py changepassword <email>`). Existing users keep their password and settings;
  roles from the backup are only added. Users without an e-mail address are skipped.
- Records that point to missing bookings, messages or pilots, and duplicate availability entries, are skipped.

## Importing an SQLite database

Admins can upload an SQLite database of this site (for example a local `db.sqlite3`, such as one filled by
`import_mssql_backup`) under *Manage → Import data*. Its users, bookings, pilot assignments, booking history,
pilot availability and sent SMS messages are copied into the configured database, e.g. the PostgreSQL database
of a deployed site. The same works from the command line:

```bash
python manage.py import_sqlite /path/to/db.sqlite3 --dry-run   # show what would be imported
python manage.py import_sqlite /path/to/db.sqlite3
```

- It works like `import_mssql_backup`: records keep their IDs and timestamps, importing again only updates
  changed records, nothing is sent, and users are matched by e-mail (existing users keep their password and
  settings; roles are only added). New users keep their password and active flag from the file.
- The import runs in one transaction; if it fails, nothing is saved.
- Large imports take a while. The Docker image gives requests up to `GUNICORN_TIMEOUT` seconds (default 120).
  Cloud Run limits uploads to 32 MB; for larger files, run the command with `DATABASE_URL` pointing to the
  deployed database (e.g. through the Cloud SQL Auth Proxy).

## Configuration

See [`.env.example`](.env.example) for all environment variables (secret key, hosts, SMS/SMTP
credentials, booking coordinator, passenger and video fees, site content and language).

Without Docker, `manage.py` (and gunicorn) automatically load `tandem_django/.env` if it exists. Real
environment variables take precedence, e.g. `DJANGO_DEBUG=1 python manage.py runserver`. Use
`DJANGO_ENV_FILE=/path/to/file` to load a different file. Write values unquoted, one `KEY=value` per
line (the same format as `docker run --env-file`).

## Differences from the .NET version

- Login uses e-mail and password. External logins and two-factor authentication were left out.
- Phone numbers are validated with the Nexmo API when it's enabled. Otherwise they're normalized
  locally (8-digit numbers get the Norwegian `47` prefix).
- The public booking wizard rejects dates in the past.
- When a pilot adds availability that lets a booking without a pilot be assigned, the pilot and the
  passenger are now notified.
- Existing SQL Server data can be imported from a backup with `import_mssql_backup`, and SQLite databases of
  this site under *Manage → Import data* (see above).
