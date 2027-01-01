#!/usr/bin/env bash
# Sauvegarde la base de Maillon dans vps/sauvegardes (14 jours gardés). À recopier hors du VPS.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
mkdir -p sauvegardes
f="sauvegardes/base-$(date +%F_%H%M%S).dump"
docker exec maillon-production-postgres-1 sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$f.tmp"
mv "$f.tmp" "$f"
find sauvegardes -name 'base-*.dump' -mtime +14 -delete
echo "$(date '+%F %T') sauvegarde : $f ($(du -h "$f" | cut -f1))"
