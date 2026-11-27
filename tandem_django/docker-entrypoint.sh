#!/bin/sh
set -e

python manage.py migrate --noinput

# Optionally create an initial admin user on first start.
if [ -n "$DJANGO_SUPERUSER_EMAIL" ] && [ -n "$DJANGO_SUPERUSER_PASSWORD" ]; then
    python manage.py createsuperuser --noinput --email "$DJANGO_SUPERUSER_EMAIL" \
        --name "${DJANGO_SUPERUSER_NAME:-Admin}" 2>/dev/null || true
fi

exec "$@"
