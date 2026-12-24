#!/bin/sh
# Saves the database to backups/ and keeps the newest 7 files. How to restore: docs/DEPLOY.md.
set -eu
cd "$(dirname "$0")/.."
umask 077 # only you can read the files
mkdir -p backups
file="backups/tomato-$(date +%Y-%m-%d-%H%M%S).dump"

docker compose exec -T postgres pg_dump -U tomato --format=custom tomato > "$file.partial"
# Read the file back, so that a broken backup never replaces a good one.
docker compose exec -T postgres pg_restore --list < "$file.partial" > /dev/null
mv "$file.partial" "$file"

# The date is in the name, so sorting by name sorts by age.
find backups -name 'tomato-*.dump' | sort -r | tail -n +8 | while IFS= read -r old; do rm -- "$old"; done
echo "Saved $file"
