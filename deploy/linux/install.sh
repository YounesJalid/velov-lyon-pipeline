#!/usr/bin/env bash
# Installe (ou met à jour) le collecteur Vélo'v sur une machine Linux toujours allumée
# (VM cloud gratuite, Raspberry Pi...). Idempotent : peut être relancé pour mettre à jour.
#
#   curl -fsSL https://raw.githubusercontent.com/YounesJalid/velov-lyon-pipeline/main/deploy/linux/install.sh | bash
#   # ou, depuis un clone : bash deploy/linux/install.sh
#
# Variables facultatives :
#   APP_DIR        dossier d'installation       (défaut : ~/velov-lyon-pipeline)
#   REPO_URL       dépôt à cloner               (défaut : dépôt GitHub public)
#   BRANCH         branche à déployer           (défaut : main)
#   PYTHON         interpréteur Python >= 3.11  (défaut : python3)
#   SKIP_SYSTEMD=1 ne pas installer le minuteur systemd (tests, conteneurs)
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/YounesJalid/velov-lyon-pipeline.git}"
BRANCH="${BRANCH:-main}"
APP_DIR="${APP_DIR:-$HOME/velov-lyon-pipeline}"
PYTHON="${PYTHON:-python3}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

log() { printf '[velov-install] %s\n' "$*"; }

# 1. Prérequis
for cmd in git "$PYTHON"; do
    command -v "$cmd" >/dev/null || { log "commande manquante : $cmd"; exit 1; }
done
"$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
    || { log "Python >= 3.11 requis ($("$PYTHON" --version))"; exit 1; }

# 2. Code : clone, ou mise à jour en avance rapide uniquement (jamais de réécriture).
if [ -d "$APP_DIR/.git" ]; then
    log "mise à jour de $APP_DIR ($BRANCH)"
    if [ -n "$(git -C "$APP_DIR" status --porcelain)" ]; then
        log "modifications locales dans $APP_DIR : arrêt"; exit 1
    fi
    git -C "$APP_DIR" fetch --quiet origin "$BRANCH"
    git -C "$APP_DIR" checkout --quiet "$BRANCH"
    git -C "$APP_DIR" merge --quiet --ff-only "origin/$BRANCH"
else
    log "clonage dans $APP_DIR"
    git clone --quiet --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
fi

# 3. Environnement Python dédié
"$PYTHON" -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/python" -m pip install --quiet --upgrade pip
"$APP_DIR/.venv/bin/python" -m pip install --quiet -e "$APP_DIR"

# 4. Collecte d'essai : échoue tout de suite si le réseau ou la base posent problème.
log "collecte d'essai"
(cd "$APP_DIR" && .venv/bin/velov-collect)

# 5. Minuteurs systemd (utilisateur) : collecte toutes les 5 minutes, vérification
#    (velov-alert) toutes les 10 minutes et résumé quotidien. Sans canal configuré
#    dans $APP_DIR/.env, les alertes s'écrivent seulement dans le journal (journalctl).
if [ "${SKIP_SYSTEMD:-0}" = "1" ]; then
    log "SKIP_SYSTEMD=1 : minuteurs non installés"
    exit 0
fi
mkdir -p "$UNIT_DIR"
for unit in velov-collector velov-alert velov-alert-summary; do
    for ext in service timer; do
        sed "s|@APP_DIR@|$APP_DIR|g" "$APP_DIR/deploy/linux/$unit.$ext" > "$UNIT_DIR/$unit.$ext"
    done
done
systemctl --user daemon-reload
systemctl --user enable --now velov-collector.timer velov-alert.timer velov-alert-summary.timer

# Sans « linger », les services utilisateur s'arrêtent à la déconnexion SSH.
if ! loginctl show-user "$USER" --property=Linger 2>/dev/null | grep -q 'Linger=yes'; then
    if ! loginctl enable-linger "$USER" 2>/dev/null; then
        log "À faire une fois (droits administrateur) : sudo loginctl enable-linger $USER"
    fi
fi

log "installé. Vérifier avec :"
log "  systemctl --user list-timers 'velov-*'"
log "  cd $APP_DIR && .venv/bin/velov-check && .venv/bin/velov-alert --dry-run"
