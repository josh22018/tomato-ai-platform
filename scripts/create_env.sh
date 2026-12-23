#!/bin/sh
# Creates .env from .env.example and fills in random secrets. Add the two provider keys yourself.
set -eu
cd "$(dirname "$0")/.."
if [ -e .env ]; then
    echo ".env already exists. Nothing was changed." >&2
    exit 1
fi
umask 077 # only you can read the file
while IFS= read -r line; do
    case "$line" in
        *=GENERATE) echo "${line%GENERATE}$(openssl rand -hex 24)" ;;
        *) echo "$line" ;;
    esac
done < .env.example > .env
echo "Created .env. Now set GROQ_API_KEY and GEMINI_API_KEY in it."
