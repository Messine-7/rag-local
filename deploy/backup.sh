#!/usr/bin/env bash
# Sauvegarde du RAG local (phase 8.3), lancée chaque nuit par un timer systemd
# (install-backup-timer.sh), ou à la main :  bash deploy/backup.sh
#
# Ce qui est sauvegardé, dans BACKUP_DIR (par défaut D:\RAG-local-sauvegardes, un autre disque
# que celui de WSL et des volumes Docker) :
#   db/AAAAMMJJ-HHMM-rag.dump      base du RAG : comptes, droits, documents, chunks et vecteurs,
#                                  conversations, journal d'accès, couche sémantique… (pg_dump -Fc)
#   db/AAAAMMJJ-HHMM-metier.dump   base métier (Chinook)
#   db/AAAAMMJJ-HHMM-roles.sql     rôles Postgres (pg_dumpall --roles-only)
#   uploads/<sha256>.pdf           PDF d'origine : copiés une fois (un PDF ne change jamais de
#                                  contenu sous son empreinte) ; jamais effacés de la sauvegarde
#
# Rétention des dumps : BACKUP_KEEP_DAYS jours (14 par défaut), plus celui du 1er de chaque mois
# pendant un an. Chaque dump est relu (pg_restore --list) avant d'être compté comme bon.
# Chaque passage est noté dans la table backup_runs : la supervision alerte si la dernière
# sauvegarde réussie a plus de BACKUP_MAX_AGE_HOURS heures, ou si la dernière a échoué.
#
# Vérifier qu'une sauvegarde se restaure : bash deploy/restore-check.sh
set -uo pipefail

deploy_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(dirname "$deploy_dir")"
cd "$repo" || exit 1

# Réglages : variables d'environnement, sinon .env, sinon défauts
env_value() { [[ -f .env ]] && sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r"'"'"; }
BACKUP_DIR="${BACKUP_DIR:-$(env_value BACKUP_DIR)}"
BACKUP_DIR="${BACKUP_DIR:-/mnt/d/RAG-local-sauvegardes}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-$(env_value BACKUP_KEEP_DAYS)}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"

log_file="$deploy_dir/backup.log"
log() { printf '%s  %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" | tee -a "$log_file"; }

db="$(docker ps -q --filter label=com.docker.compose.project=rag-local \
  --filter label=com.docker.compose.service=db | head -1)"
if [[ -z "$db" ]]; then
  log "échec : conteneur de la base introuvable (le RAG tourne-t-il ?)"
  exit 1
fi
psql_rag() { docker exec -i "$db" psql -U rag -d rag -v ON_ERROR_STOP=1 -Atq "$@"; }

target_label="$BACKUP_DIR"
if command -v wslpath >/dev/null 2>&1 && [[ "$BACKUP_DIR" == /mnt/* ]]; then
  target_label="$(wslpath -w "$BACKUP_DIR")"
fi
run_id="$(psql_rag -c "INSERT INTO backup_runs (target) VALUES ('${target_label//\'/\'\'}') RETURNING id")"
started=$(date +%s)
stamp="$(date '+%Y%m%d-%H%M')"

fail() {
  log "échec : $1"
  local msg="${1//\'/\'\'}"
  psql_rag -c "UPDATE backup_runs SET finished_at = now(), ok = false,
    detail = jsonb_build_object('error', '$msg', 'seconds', $(($(date +%s) - started)))
    WHERE id = $run_id" >/dev/null
  exit 1
}

mkdir -p "$BACKUP_DIR/db" "$BACKUP_DIR/uploads" || fail "dossier $BACKUP_DIR impossible à créer"
log "sauvegarde $stamp vers $target_label"

# 1. Bases : pg_dump au format custom (compressé, restaurable table par table), écrit d'abord
#    sous un nom provisoire : un dump interrompu ne passe jamais pour bon
for base in rag metier; do
  out="$BACKUP_DIR/db/$stamp-$base.dump"
  docker exec "$db" pg_dump -U rag -d "$base" -Fc --no-owner >"$out.part" \
    || fail "pg_dump de la base $base"
  docker exec -i "$db" pg_restore --list <"$out.part" >/dev/null \
    || fail "dump de la base $base illisible (pg_restore --list)"
  mv "$out.part" "$out"
done
docker exec "$db" pg_dumpall -U rag --roles-only >"$BACKUP_DIR/db/$stamp-roles.sql" \
  || fail "pg_dumpall --roles-only"

# 2. PDF : seuls les nouveaux sont copiés (cp -n), par un conteneur jetable qui monte le volume
volume="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' "$db")"
uploads_volume="${volume%pgdata}uploads"
image="$(docker inspect -f '{{.Config.Image}}' "$db")"
copied="$(docker run --rm --entrypoint sh -v "$uploads_volume:/src:ro" -v "$BACKUP_DIR/uploads:/dst" \
  "$image" -c 'n=0; for f in /src/*.pdf; do [ -e "$f" ] || continue;
    [ -e "/dst/${f##*/}" ] || { cp "$f" /dst/ && n=$((n+1)); }; done; echo $n')" \
  || fail "copie des PDF (volume $uploads_volume)"

# 3. Rétention : dumps de plus de BACKUP_KEEP_DAYS jours, sauf ceux du 1er du mois (un an)
removed=0
while IFS= read -r -d '' file; do
  name="$(basename "$file")"
  day="${name:6:2}"
  age_days=$((($(date +%s) - $(stat -c %Y "$file")) / 86400))
  if [[ "$day" != "01" || $age_days -gt 366 ]]; then
    rm -f "$file" && removed=$((removed + 1))
  fi
done < <(find "$BACKUP_DIR/db" -maxdepth 1 -type f \( -name '*.dump' -o -name '*.sql' \) \
  -mtime +"$BACKUP_KEEP_DAYS" -print0)
find "$BACKUP_DIR/db" -maxdepth 1 -name '*.part' -mmin +60 -delete

size() { stat -c %s "$1"; }
rag_bytes=$(size "$BACKUP_DIR/db/$stamp-rag.dump")
metier_bytes=$(size "$BACKUP_DIR/db/$stamp-metier.dump")
pdf_count=$(find "$BACKUP_DIR/uploads" -maxdepth 1 -name '*.pdf' | wc -l)
pdf_bytes=$(du -sb "$BACKUP_DIR/uploads" | cut -f1)
seconds=$(($(date +%s) - started))
psql_rag -c "UPDATE backup_runs SET finished_at = now(), ok = true, detail = jsonb_build_object(
    'stamp', '$stamp', 'rag_bytes', $rag_bytes, 'metier_bytes', $metier_bytes,
    'pdf_count', $pdf_count, 'pdf_bytes', $pdf_bytes, 'pdf_copied', $copied,
    'dumps_removed', $removed, 'total_bytes', $((rag_bytes + metier_bytes + pdf_bytes)),
    'seconds', $seconds) WHERE id = $run_id" >/dev/null
log "réussie en ${seconds} s : rag $((rag_bytes / 1024)) Ko, metier $((metier_bytes / 1024)) Ko, $pdf_count PDF ($copied nouveaux), $removed ancien(s) dump(s) supprimé(s)"
