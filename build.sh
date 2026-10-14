#!/usr/bin/env bash
# Build/deploy step: run on every deploy.
set -o errexit
pip install -r requirements.txt
python manage.py collectstatic --no-input
python manage.py migrate --no-input
# Creates the platform operator from DJANGO_SUPERUSER_* env vars; harmless if it already exists.
python manage.py createsuperuser --no-input || true
