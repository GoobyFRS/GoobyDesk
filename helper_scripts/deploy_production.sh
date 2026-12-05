#!/bin/bash
# Deploy one verified origin/main revision to the root-owned installation.
set -eEuo pipefail

PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 077

CONFIG_FILE=/etc/goobydesk/deploy-path
BACKUP_DIR=/var/backups/goobydesk
SERVICE_NAME=goobydesk.service

run_git() {
    (
        umask 022
        /usr/bin/env -i PATH="$PATH" HOME=/root GIT_CONFIG_GLOBAL=/dev/null \
            GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 \
            git -c core.hooksPath=/dev/null -C "$APP_DIR" "$@"
    )
}

install_dependencies() {
    (
        cd "$APP_DIR"
        umask 022
        /usr/bin/env -i PATH="$PATH" HOME=/root \
            "$APP_DIR/venv/bin/python" -I -m pip install --no-input \
            -r "$APP_DIR/requirements.txt"
    )
}

deploy() {
    local branch
    local tracked_changes
    local backup_path
    local deployed_revision

    branch=$(run_git symbolic-ref --quiet --short HEAD)
    if [ "$branch" != main ]; then
        echo "ERROR: Deployment checkout must be on main" >&2
        return 1
    fi
    tracked_changes=$(run_git status --porcelain --untracked-files=no)
    if [ -n "$tracked_changes" ]; then
        echo "ERROR: Deployment checkout has tracked local changes" >&2
        return 1
    fi

    run_git fetch --no-tags --prune origin main
    if ! run_git merge-base --is-ancestor HEAD "$EXPECTED_SHA" \
        || ! run_git merge-base --is-ancestor "$EXPECTED_SHA" FETCH_HEAD; then
        echo "ERROR: Requested revision is not a fast-forward on origin/main" >&2
        return 1
    fi
    if [ ! -d "$APP_DIR/prod_data" ] || [ -L "$APP_DIR/prod_data" ]; then
        echo "ERROR: Production data directory is missing or is a symbolic link" >&2
        return 1
    fi
    if [ -L "$BACKUP_DIR" ]; then
        echo "ERROR: Backup directory must not be a symbolic link" >&2
        return 1
    fi
    install -d -o root -g root -m 0700 "$BACKUP_DIR"

    systemctl stop "$SERVICE_NAME"
    backup_path=$(mktemp "$BACKUP_DIR/prod_data.XXXXXXXX.tar.gz")
    tar -czf "$backup_path" -C "$APP_DIR" prod_data
    echo "Production data backup: $backup_path"

    run_git merge --ff-only "$EXPECTED_SHA"
    deployed_revision=$(run_git rev-parse HEAD)
    if [ "$deployed_revision" != "$EXPECTED_SHA" ]; then
        echo "ERROR: Checkout does not match the requested revision" >&2
        return 1
    fi
    install_dependencies
    systemctl start "$SERVICE_NAME"
    sleep 5
    systemctl is-active --quiet "$SERVICE_NAME"
    echo "Deployed revision: $deployed_revision"
}

main() {
    if [ "$EUID" -ne 0 ] || [ "$#" -ne 1 ] \
        || ! [[ "${1:-}" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]; then
        echo "ERROR: Run as root with exactly one full lowercase commit SHA" >&2
        return 1
    fi
    EXPECTED_SHA=$1
    if [ ! -f "$CONFIG_FILE" ] || [ -L "$CONFIG_FILE" ]; then
        echo "ERROR: Missing or invalid deployment configuration" >&2
        return 1
    fi
    local config_owner config_mode
    config_owner=$(stat -c '%u' "$CONFIG_FILE")
    config_mode=$(stat -c '%a' "$CONFIG_FILE")
    if [ "$config_owner" != 0 ] || [ "$config_mode" != 600 ]; then
        echo "ERROR: Deployment configuration must be root-owned and mode 600" >&2
        return 1
    fi
    IFS= read -r APP_DIR < "$CONFIG_FILE"
    case "$APP_DIR" in
        /*) ;;
        *) echo "ERROR: Deployment path must be absolute" >&2; return 1 ;;
    esac
    case "$APP_DIR" in
        *[!a-zA-Z0-9_./-]*)
            echo "ERROR: Deployment path contains unsupported characters" >&2
            return 1
            ;;
    esac
    if [ ! -d "$APP_DIR" ] || [ "$(realpath "$APP_DIR")" != "$APP_DIR" ]; then
        echo "ERROR: Deployment path must be an existing canonical directory" >&2
        return 1
    fi
    install -d -o root -g root -m 0700 /run/goobydesk-deploy
    exec 9>/run/goobydesk-deploy/lock
    if ! flock -n 9; then
        echo "ERROR: Another deployment is already running" >&2
        return 1
    fi
    trap 'echo "ERROR: Deployment failed; check the service and backup before retrying." >&2' ERR
    deploy
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
