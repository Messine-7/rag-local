#!/usr/bin/env bash
# Installe le service et le timer systemd de la sauvegarde nocturne (deploy/backup.sh).
# À lancer une seule fois sur le PC fixe, dans WSL, avec son compte habituel :
#   bash deploy/install-backup-timer.sh
# (sudo est demandé pour écrire dans /etc/systemd/system)
#
# Tous les jours à 00:30, avant la fenêtre d'ingestion de nuit (01:00-06:00). Persistent=true :
# une sauvegarde manquée (PC éteint, WSL arrêté) est faite au redémarrage suivant.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
user="$(id -un)"

if [[ "$(ps -p 1 -o comm=)" != "systemd" ]]; then
  echo "systemd n'est pas actif dans WSL (voir install-timer.sh)." >&2
  exit 1
fi

sudo tee /etc/systemd/system/rag-local-backup.service >/dev/null <<EOF
[Unit]
Description=Sauvegarde du RAG local (bases et PDF)
Wants=docker.service
After=docker.service

[Service]
Type=oneshot
User=$user
WorkingDirectory=$repo
ExecStart=/bin/bash $repo/deploy/backup.sh
TimeoutStartSec=1h
EOF

sudo tee /etc/systemd/system/rag-local-backup.timer >/dev/null <<EOF
[Unit]
Description=Sauvegarde nocturne du RAG local

[Timer]
OnCalendar=*-*-* 00:30:00
Persistent=true
RandomizedDelaySec=5min

[Install]
WantedBy=timers.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now rag-local-backup.timer

echo "Timer installé. Prochaine sauvegarde : systemctl list-timers rag-local-backup.timer"
echo "Tout de suite : sudo systemctl start rag-local-backup  (journal : $repo/deploy/backup.log)"
