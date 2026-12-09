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

update_gunicorn_control_socket_setting() {
    local unit_file=${1:-/etc/systemd/system/goobydesk.service}
    local resolved_unit
    local migration_result

    if [ -L "$unit_file" ]; then
        resolved_unit=$(readlink -f "$unit_file") || {
            echo "ERROR: $unit_file is a dangling systemd unit symlink" >&2
            return 1
        }
        case "$resolved_unit" in
            /etc/systemd/*|/usr/lib/systemd/*|/lib/systemd/*) ;;
            *)
                echo "ERROR: $unit_file resolves outside an allowed systemd unit path" >&2
                return 1
                ;;
        esac
        if [ ! -f "$resolved_unit" ]; then
            echo "ERROR: $unit_file must resolve to a regular systemd unit file" >&2
            return 1
        fi
    elif [ -e "$unit_file" ] && [ ! -f "$unit_file" ]; then
        echo "ERROR: $unit_file must be a regular systemd unit file" >&2
        return 1
    elif [ ! -e "$unit_file" ]; then
        return 0
    fi

    migration_result=$(
        python3 - "$unit_file" <<'PY'
import os
import re
import shlex
import stat
import sys
import tempfile
from pathlib import Path


unit_path = Path(sys.argv[1]).absolute()
unit_text = unit_path.read_text(encoding="utf-8")
unit_lines = unit_text.splitlines(keepends=True)
changed = False
found_gunicorn = False
line_index = 0

exec_start_pattern = re.compile(r"^([ \t]*ExecStart[ \t]*=)(.*)$")

while line_index < len(unit_lines):
    exec_start_match = exec_start_pattern.match(
        unit_lines[line_index].rstrip("\r\n")
    )
    if exec_start_match is None:
        line_index += 1
        continue

    physical_indexes = [line_index]
    logical_entry = exec_start_match.group(2).strip()
    while logical_entry.endswith("\\"):
        logical_entry = logical_entry[:-1].rstrip()
        line_index += 1
        if line_index >= len(unit_lines):
            break
        physical_indexes.append(line_index)
        logical_entry = (
            logical_entry + " "
            + unit_lines[line_index].strip().rstrip("\\").strip()
        )

    try:
        logical_arguments = shlex.split(logical_entry, posix=True)
    except ValueError:
        line_index += 1
        continue
    if not logical_arguments:
        line_index += 1
        continue

    executable = logical_arguments[0]
    if os.path.basename(executable) != "gunicorn":
        line_index += 1
        continue

    found_gunicorn = True
    if "--no-control-socket" in logical_arguments:
        line_index += 1
        continue

    for physical_index in physical_indexes:
        physical_line = unit_lines[physical_index].rstrip("\r\n")
        executable_start = physical_line.find(executable)
        if executable_start < 0:
            continue
        executable_end = executable_start + len(executable)
        if executable_start > 0:
            preceding_character = physical_line[executable_start - 1]
            if preceding_character in "\"'":
                closing_quote = physical_line.find(
                    preceding_character,
                    executable_end,
                )
                if closing_quote >= 0:
                    executable_end = closing_quote + 1
        if executable_end < len(physical_line):
            following_character = physical_line[executable_end]
            if following_character not in " \t\\":
                continue
        if executable_start > 0:
            preceding_character = physical_line[executable_start - 1]
            if preceding_character not in " \t=\"'":
                continue
        line_ending = (
            "\r\n"
            if unit_lines[physical_index].endswith("\r\n")
            else "\n"
            if unit_lines[physical_index].endswith("\n")
            else ""
        )
        unit_lines[physical_index] = (
            physical_line[:executable_end]
            + " --no-control-socket"
            + physical_line[executable_end:]
            + line_ending
        )
        changed = True
        break

    line_index += 1

if not found_gunicorn:
    print("unchanged")
    raise SystemExit(0)
if not changed:
    print("unchanged")
    raise SystemExit(0)

unit_stat = unit_path.stat()
descriptor, temporary_name = tempfile.mkstemp(
    prefix=".goobydesk-unit.",
    dir=unit_path.parent,
)
try:
    with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
        temporary_file.write("".join(unit_lines))
        temporary_file.flush()
        os.fsync(temporary_file.fileno())
    os.chmod(temporary_name, stat.S_IMODE(unit_stat.st_mode))
    os.chown(temporary_name, unit_stat.st_uid, unit_stat.st_gid)
    os.replace(temporary_name, unit_path)
except BaseException:
    if os.path.exists(temporary_name):
        os.unlink(temporary_name)
    raise

print("updated")
PY
    ) || {
        echo "ERROR: Failed to update $unit_file" >&2
        return 1
    }

    if [ "$migration_result" = "updated" ]; then
        systemctl daemon-reload
    fi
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
    if ! update_gunicorn_control_socket_setting; then
        echo "ERROR: Failed to migrate the systemd unit; restarting the service" >&2
        systemctl start "$SERVICE_NAME"
        return 1
    fi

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
