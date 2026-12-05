#!/usr/bin/env bash
# Vérifie que la dernière sauvegarde se restaure (phase 8.3), sans toucher au RAG en service :
# restaure les dumps dans un Postgres jetable, compare le nombre de lignes des tables
# principales avec la base en service, et vérifie que chaque document a son PDF sauvegardé.
#   bash deploy/restore-check.sh            (dernière sauvegarde)
#   bash deploy/restore-check.sh 20261205-0030
# La restauration réelle (après une panne) est décrite dans le README, « Sauvegardes ».
set -euo pipefail

deploy_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$(dirname "$deploy_dir")"
env_value() { [[ -f .env ]] && sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r"'"'"; }
BACKUP_DIR="${BACKUP_DIR:-$(env_value BACKUP_DIR)}"
BACKUP_DIR="${BACKUP_DIR:-/mnt/d/RAG-local-sauvegardes}"

stamp="${1:-$(find "$BACKUP_DIR/db" -maxdepth 1 -name '*-rag.dump' -printf '%f\n' | sort | tail -1 | cut -c1-13)}"
[[ -n "$stamp" && -f "$BACKUP_DIR/db/$stamp-rag.dump" ]] || {
  echo "aucune sauvegarde $stamp dans $BACKUP_DIR/db" >&2
  exit 1
}

db="$(docker ps -q --filter label=com.docker.compose.project=rag-local \
  --filter label=com.docker.compose.service=db | head -1)"
image="$(docker inspect -f '{{.Config.Image}}' "$db")"
check="rag-restore-check"
docker rm -f "$check" >/dev/null 2>&1 || true
trap 'docker rm -f "$check" >/dev/null 2>&1 || true' EXIT

echo "sauvegarde $stamp → Postgres jetable ($image)"
docker run -d --name "$check" -e POSTGRES_USER=rag -e POSTGRES_PASSWORD=verif -e POSTGRES_DB=rag \
  "$image" >/dev/null
for _ in $(seq 1 60); do
  docker exec "$check" pg_isready -U rag -d rag >/dev/null 2>&1 && break
  sleep 1
done
sleep 2 # premier démarrage : l'initialisation redémarre le serveur

# Rôles d'abord (les droits et la Row-Level Security les citent) ; « rag » existe déjà
docker exec -i "$check" psql -U rag -d postgres -q <"$BACKUP_DIR/db/$stamp-roles.sql" >/dev/null 2>&1 || true
docker exec "$check" createdb -U rag metier
for base in rag metier; do
  docker exec -i "$check" pg_restore -U rag -d "$base" --no-owner --exit-on-error \
    <"$BACKUP_DIR/db/$stamp-$base.dump"
done

count() { docker exec "$1" psql -U rag -d "$2" -Atc "SELECT count(*) FROM $3"; }
status=0
printf '%-22s %10s %10s\n' "table" "sauvegarde" "en service"
for spec in rag:users rag:groups rag:collections rag:documents rag:chunks rag:conversations \
  rag:messages rag:access_log rag:semantic_entries metier:invoice metier:track; do
  base="${spec%%:*}" table="${spec#*:}"
  saved="$(count "$check" "$base" "$table")"
  live="$(count "$db" "$base" "$table")"
  mark=""
  # La base en service a pu grandir depuis la sauvegarde ; moins de lignes serait anormal
  if ((saved > live)); then mark="  ← plus que la base en service ?"; status=1; fi
  printf '%-22s %10s %10s%s\n' "$base.$table" "$saved" "$live" "$mark"
done

missing=0
while read -r sha; do
  [[ -z "$sha" || -f "$BACKUP_DIR/uploads/$sha.pdf" ]] || missing=$((missing + 1))
done < <(docker exec "$check" psql -U rag -d rag -Atc "SELECT DISTINCT sha256 FROM documents")
echo "PDF des documents absents de la sauvegarde : $missing"
((missing == 0)) || status=1

if ((status == 0)); then echo "restauration vérifiée"; else echo "à examiner" >&2; fi
exit "$status"
