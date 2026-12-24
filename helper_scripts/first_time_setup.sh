#!/bin/bash

# GoobyDesk First Time Setup Script
# This script automates the basic installation and configuration of GoobyDesk

set -euo pipefail

# Color codes for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
TARGET_DIR=${TARGET_DIR:-/var/www/GoobyDesk}
RUNTIME_USER=goober
RUNTIME_GROUP=goober
LOGFILE=/var/log/goobydesk.log
# New installs use the latest origin/main. To install one specific commit instead,
# set GOOBYDESK_SOURCE_REVISION to its full SHA. It must be on origin/main.
SOURCE_REVISION=${GOOBYDESK_SOURCE_REVISION:-}
REPOSITORY_URL=https://github.com/GoobyFRS/GoobyDesk.git

if [ -n "$SOURCE_REVISION" ] && [[ ! "$SOURCE_REVISION" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]; then
    echo "ERROR: GOOBYDESK_SOURCE_REVISION must be a full lowercase commit SHA" >&2
    exit 1
fi

echo -e "${GREEN}=============================================${NC}"
echo -e "${GREEN}===== GoobyDesk First-Time Setup Script =====${NC}"
echo -e "${GREEN}=============================================${NC}"

echo "Timestamp: ${TIMESTAMP}"
echo ""

# Check if running as root or with sudo
if [ "$EUID" -ne 0 ]; then
    echo -e "${RED}Error: This script must be run as root (use sudo)${NC}"
    exit 1
fi

# Check for required commands
for cmd in git python3 pip systemctl getent groupadd useradd passwd id realpath runuser; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "ERROR: Required command '$cmd' not found"
        exit 1
    fi
done

case "$TARGET_DIR" in
    /*) ;;
    *) echo "ERROR: TARGET_DIR must be an absolute path" >&2; exit 1 ;;
esac
case "$TARGET_DIR" in
    *[!a-zA-Z0-9_./-]*)
        echo "ERROR: TARGET_DIR contains unsupported characters" >&2
        exit 1
        ;;
esac
TARGET_DIR=$(realpath -m "$TARGET_DIR")
case "$TARGET_DIR" in
    /|/home|/home/*|/root|/root/*|/run/user|/run/user/*|/tmp|/tmp/*|/var/tmp|/var/tmp/*)
        echo "ERROR: TARGET_DIR is incompatible with service isolation" >&2
        exit 1
        ;;
esac
if systemctl is-active --quiet goobydesk.service; then
    echo "ERROR: Stop goobydesk.service before running first-time setup" >&2
    exit 1
fi

# Fail rather than repurpose an existing login or shared account.
echo "Ensuring dedicated system account exists..."
if ! getent passwd "$RUNTIME_USER" >/dev/null; then
    if getent group "$RUNTIME_GROUP" >/dev/null; then
        echo "ERROR: Group $RUNTIME_GROUP already exists without the service account" >&2
        exit 1
    fi
    groupadd --system "$RUNTIME_GROUP"
    useradd --system --gid "$RUNTIME_GROUP" --home-dir /nonexistent \
        --no-create-home --shell /usr/sbin/nologin "$RUNTIME_USER"
fi

ACCOUNT_RECORD=$(getent passwd "$RUNTIME_USER")
ACCOUNT_UID=$(id -u "$RUNTIME_USER")
ACCOUNT_GID=$(id -g "$RUNTIME_USER")
SYSTEM_UID_MAX=
if [ -f /etc/login.defs ]; then
    SYSTEM_UID_MAX=$(awk '$1 == "SYS_UID_MAX" { print $2; exit }' /etc/login.defs)
fi
SYSTEM_UID_MAX=${SYSTEM_UID_MAX:-999}
GROUP_RECORD=$(getent group "$RUNTIME_GROUP") || {
    echo "ERROR: Service group $RUNTIME_GROUP is missing" >&2
    exit 1
}
GROUP_GID=$(printf '%s\n' "$GROUP_RECORD" | cut -d: -f3)
GROUP_MEMBERS=$(printf '%s\n' "$GROUP_RECORD" | cut -d: -f4)
ACCOUNT_HOME=$(printf '%s\n' "$ACCOUNT_RECORD" | cut -d: -f6)
ACCOUNT_SHELL=$(printf '%s\n' "$ACCOUNT_RECORD" | cut -d: -f7)
ACCOUNT_STATUS=$(passwd -S "$RUNTIME_USER")
if [ "$ACCOUNT_UID" -eq 0 ] || [ "$ACCOUNT_UID" -gt "$SYSTEM_UID_MAX" ] \
    || [ "$ACCOUNT_GID" != "$GROUP_GID" ] \
    || [ "$(id -G "$RUNTIME_USER")" != "$GROUP_GID" ] \
    || [ -n "$GROUP_MEMBERS" ] || [ "$ACCOUNT_HOME" != "/nonexistent" ] \
    || [ "$ACCOUNT_SHELL" != "/usr/sbin/nologin" ]; then
    echo "ERROR: Existing $RUNTIME_USER account is not a dedicated non-login service account" >&2
    exit 1
fi
case "$ACCOUNT_STATUS" in
    "$RUNTIME_USER L "*) ;;
    *) echo "ERROR: Service account password must be locked" >&2; exit 1 ;;
esac
if getent passwd | awk -F: -v group_id="$GROUP_GID" -v user="$RUNTIME_USER" \
    '$4 == group_id && $1 != user { found = 1 } END { exit !found }'; then
    echo "ERROR: Service group $RUNTIME_GROUP is shared by another account" >&2
    exit 1
fi

# Navigate to /var/www/
echo "Ensuring target parent directory exists: /var/www"
mkdir -p /var/www
cd /var/www/ || { echo "ERROR: Failed to navigate to /var/www/"; exit 1; }

# Clone or verify the GoobyDesk repository.
echo "Preparing GoobyDesk source revision: ${SOURCE_REVISION:-latest main}"
umask 022
if [ -e "$TARGET_DIR" ] && [ ! -d "$TARGET_DIR" ]; then
    echo "ERROR: $TARGET_DIR must be a directory" >&2
    exit 1
fi
FRESH_INSTALL=no
if [ -d "$TARGET_DIR" ] && [ -d "$TARGET_DIR/.git" ] && [ ! -L "$TARGET_DIR/.git" ]; then
    echo "Verifying existing GoobyDesk repository..."
else
    if [ -L "$TARGET_DIR/.git" ]; then
        echo "ERROR: $TARGET_DIR/.git must not be a symbolic link" >&2
        exit 1
    fi
    if [ -d "$TARGET_DIR" ]; then
        echo "ERROR: Existing target directory is not a GoobyDesk Git checkout" >&2
        exit 1
    fi
    mkdir -p "$TARGET_DIR"
    FRESH_INSTALL=yes
    /usr/bin/env -i PATH="$PATH" HOME=/root GIT_CONFIG_GLOBAL=/dev/null \
        GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 \
        git -c core.hooksPath=/dev/null init -q "$TARGET_DIR" || {
            echo "ERROR: Failed to initialize repository" >&2
            exit 1
        }
    /usr/bin/env -i PATH="$PATH" HOME=/root GIT_CONFIG_GLOBAL=/dev/null \
        GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 \
        git -c core.hooksPath=/dev/null -C "$TARGET_DIR" remote add origin "$REPOSITORY_URL" || {
            echo "ERROR: Failed to add GoobyDesk origin" >&2
            exit 1
        }
fi

cd "$TARGET_DIR" || { echo "ERROR: Failed to navigate to $TARGET_DIR"; exit 1; }

run_git() {
    /usr/bin/env -i PATH="$PATH" HOME=/root GIT_CONFIG_GLOBAL=/dev/null \
        GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 \
        git -c core.hooksPath=/dev/null -c core.fsmonitor=false \
        -c protocol.file.allow=never -C "$TARGET_DIR" "$@"
}

REPOSITORY_ROOT=$(run_git rev-parse --show-toplevel) || {
    echo "ERROR: $TARGET_DIR is not a Git repository" >&2
    exit 1
}
if [ "$(realpath "$REPOSITORY_ROOT")" != "$TARGET_DIR" ]; then
    echo "ERROR: TARGET_DIR must be the repository root" >&2
    exit 1
fi
ORIGIN_URL=$(run_git remote get-url origin 2>/dev/null) || {
    echo "ERROR: GoobyDesk origin is missing" >&2
    exit 1
}
if [ "$ORIGIN_URL" != "$REPOSITORY_URL" ]; then
    echo "ERROR: Origin must be $REPOSITORY_URL" >&2
    exit 1
fi
TRACKED_CHANGES=$(run_git status --porcelain --untracked-files=no) || {
    echo "ERROR: Failed to inspect the GoobyDesk checkout" >&2
    exit 1
}
if [ -n "$TRACKED_CHANGES" ]; then
    echo "ERROR: GoobyDesk checkout has tracked local changes" >&2
    exit 1
fi
if [ "$FRESH_INSTALL" = no ]; then
    while IFS= read -r status_line; do
        [ -n "$status_line" ] || continue
        case "$status_line" in
            "?? .env"|".env"|"?? prod_data/"*|"?? venv/"*|"?? __pycache__/"*)
                ;;
            *)
                echo "ERROR: Unexpected untracked source file: $status_line" >&2
                exit 1
                ;;
        esac
    done < <(run_git status --porcelain --untracked-files=all)
fi

# Use the full ref name: with --prune, a bare "main" deletes origin/main on a re-run.
run_git fetch --no-tags --prune origin \
    "refs/heads/main:refs/remotes/origin/main" || {
    echo "ERROR: Failed to fetch GoobyDesk main" >&2
    exit 1
}
if [ -z "$SOURCE_REVISION" ]; then
    # Re-running setup keeps the installed commit; the deploy script does upgrades.
    DEFAULT_REVISION=HEAD
    if [ "$FRESH_INSTALL" = yes ]; then
        DEFAULT_REVISION=refs/remotes/origin/main
    fi
    SOURCE_REVISION=$(run_git rev-parse --verify "$DEFAULT_REVISION") || {
        echo "ERROR: Failed to resolve GoobyDesk revision" >&2
        exit 1
    }
fi
run_git fetch --no-tags --prune origin \
    "$SOURCE_REVISION" || {
    echo "ERROR: Failed to fetch requested GoobyDesk revision" >&2
    exit 1
}
FETCHED_REVISION=$(run_git rev-parse FETCH_HEAD) || {
    echo "ERROR: Failed to verify requested GoobyDesk revision" >&2
    exit 1
}
if [ "$FETCHED_REVISION" != "$SOURCE_REVISION" ]; then
    echo "ERROR: Requested GoobyDesk revision resolved unexpectedly" >&2
    exit 1
fi
run_git merge-base --is-ancestor \
    "$SOURCE_REVISION" refs/remotes/origin/main || {
    echo "ERROR: Requested GoobyDesk revision is not on origin/main" >&2
    exit 1
}
if [ "$FRESH_INSTALL" = yes ]; then
    run_git checkout -B main "$SOURCE_REVISION" || {
        echo "ERROR: Failed to check out requested GoobyDesk revision" >&2
        exit 1
    }
fi
CURRENT_REVISION=$(run_git rev-parse HEAD) || {
    echo "ERROR: Failed to read checked-out GoobyDesk revision" >&2
    exit 1
}
if [ "$CURRENT_REVISION" != "$SOURCE_REVISION" ]; then
    echo "ERROR: Checkout does not match requested GoobyDesk revision" >&2
    exit 1
fi
echo "Verified GoobyDesk revision: $CURRENT_REVISION"

if [ -L "$TARGET_DIR/prod_data" ] || [ -L "$TARGET_DIR/.env" ]; then
    echo "ERROR: prod_data and .env must not be symbolic links" >&2
    exit 1
fi

# Create data directory
echo "Creating prod_data directory..."
(umask 077; mkdir -p "$TARGET_DIR/prod_data") || { echo "ERROR: Failed to create prod_data directory"; exit 1; }

# Copy the example configuration and seed files without overwriting existing data.
echo "Copying configuration and seed files from examples (no overwrite)..."
if [ -d example_data ]; then
    EXAMPLE_DIR=example_data
else
    EXAMPLE_DIR=.
fi

copy_example() {
    local source_file=$1
    local destination_file=$2

    if [ ! -f "$source_file" ]; then
        echo "ERROR: Required example file not found: $source_file" >&2
        return 1
    fi
    if [ -L "$destination_file" ]; then
        echo "ERROR: Destination must not be a symbolic link: $destination_file" >&2
        return 1
    fi
    if [ -e "$destination_file" ] && [ ! -f "$destination_file" ]; then
        echo "ERROR: Destination is not a regular file: $destination_file" >&2
        return 1
    fi
    if [ -f "$destination_file" ]; then
        return 0
    fi
    (umask 077; cp -n "$source_file" "$destination_file") || {
        echo "ERROR: Failed to copy $source_file to $destination_file" >&2
        return 1
    }
    if [ ! -f "$destination_file" ]; then
        echo "ERROR: Destination file was not created: $destination_file" >&2
        return 1
    fi
}

copy_example "$EXAMPLE_DIR/example_dotenv" .env
copy_example "$EXAMPLE_DIR/template_configuration.yml" prod_data/configuration.yml
copy_example "$EXAMPLE_DIR/seed_employee.json" prod_data/employee_auth.json
copy_example "$EXAMPLE_DIR/seed_api_keys.json" prod_data/api_keys.json
copy_example "$EXAMPLE_DIR/seed_hr_file.json" prod_data/hr_file.json
copy_example "$EXAMPLE_DIR/seed_tickets.json" prod_data/tickets.json
copy_example "$EXAMPLE_DIR/seed_changes.json" prod_data/changes.json
copy_example "$EXAMPLE_DIR/seed_customers.json" prod_data/customers.json
copy_example "$EXAMPLE_DIR/seed_serviceid.json" prod_data/serviceid.json

# Set ownership so the service cannot modify its application code or secrets.
echo "Restricting application and data permissions..."
chown -R root:root "$TARGET_DIR"
chmod -R go-w "$TARGET_DIR"
chown -R "$RUNTIME_USER:$RUNTIME_GROUP" "$TARGET_DIR/prod_data"
chmod -R u+rwX,go-rwx "$TARGET_DIR/prod_data"
chown "root:$RUNTIME_GROUP" "$TARGET_DIR/.env"
chmod 640 "$TARGET_DIR/.env"

# Create log file
echo "Creating log file..."
touch "$LOGFILE" || { echo "ERROR: Failed to create log file $LOGFILE"; exit 1; }
chown "$RUNTIME_USER:$RUNTIME_GROUP" "$LOGFILE"
chmod 600 "$LOGFILE"

# Create Python virtual environment
echo "Creating Python virtual environment..."
python3 -m venv venv || { echo "ERROR: Failed to create virtual environment"; exit 1; }

echo "Installing Python dependencies into venv..."
"$TARGET_DIR/venv/bin/pip" install -r requirements.txt || { echo "ERROR: Failed to install requirements"; exit 1; }

# Verify actual filesystem access before enabling the service.
for readable_path in "$TARGET_DIR/app.py" "$TARGET_DIR/.env" "$TARGET_DIR/prod_data/configuration.yml"; do
    if ! runuser -u "$RUNTIME_USER" -- test -r "$readable_path"; then
        echo "ERROR: $RUNTIME_USER cannot read $readable_path" >&2
        exit 1
    fi
done
if ! runuser -u "$RUNTIME_USER" -- test -x "$TARGET_DIR/venv/bin/gunicorn" \
    || ! runuser -u "$RUNTIME_USER" -- test -w "$TARGET_DIR/prod_data" \
    || ! runuser -u "$RUNTIME_USER" -- test -w "$LOGFILE"; then
    echo "ERROR: Service account lacks required executable or write access" >&2
    exit 1
fi
if runuser -u "$RUNTIME_USER" -- test -w "$TARGET_DIR" \
    || runuser -u "$RUNTIME_USER" -- test -w "$TARGET_DIR/app.py" \
    || runuser -u "$RUNTIME_USER" -- test -w "$TARGET_DIR/.env"; then
    echo "ERROR: Service account can modify application code or secrets" >&2
    exit 1
fi

# Install a root-owned, SHA-validating entry point for the deployment runner.
if [ -L /etc/goobydesk ] || [ -L /etc/goobydesk/deploy-path ] \
    || [ -L /usr/local/sbin/goobydesk-deploy ]; then
    echo "ERROR: Deployment helper paths must not be symbolic links" >&2
    exit 1
fi
install -d -o root -g root -m 0700 /etc/goobydesk
install -o root -g root -m 0600 /dev/null /etc/goobydesk/deploy-path
printf '%s\n' "$TARGET_DIR" > /etc/goobydesk/deploy-path
install -o root -g root -m 0755 "$TARGET_DIR/helper_scripts/deploy_production.sh" \
    /usr/local/sbin/goobydesk-deploy

# Create systemd service
[ -n "$TARGET_DIR" ] || { echo "ERROR: TARGET_DIR not set"; exit 1; }

echo "Creating systemd service..."
tee /etc/systemd/system/goobydesk.service > /dev/null <<EOF
[Unit]
Description=Gunicorn Instance serving GoobyDesk
After=network.target

[Service]
User=${RUNTIME_USER}
Group=${RUNTIME_GROUP}
WorkingDirectory=${TARGET_DIR}
Environment="PATH=${TARGET_DIR}/venv/bin"
Environment="PYTHONDONTWRITEBYTECODE=1"
ExecStart=${TARGET_DIR}/venv/bin/gunicorn --no-control-socket -w 3 -b 127.0.0.1:8000 app:app
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=${TARGET_DIR}/prod_data ${LOGFILE}
UMask=0077

[Install]
WantedBy=multi-user.target
EOF

if [ $? -ne 0 ]; then
    echo "ERROR: Failed to create systemd service file"
    exit 1
fi

echo "Reloading systemd and enabling service..."
systemctl daemon-reload || { echo "ERROR: Failed to reload systemd daemon"; exit 1; }
systemctl enable goobydesk.service || { echo "ERROR: Failed to enable service"; exit 1; }

echo
echo -e "${GREEN}=============================================${NC}"
echo -e "${GREEN}=== GoobyDesk First-Time Install Complete ===${NC}"
echo -e "${GREEN}=============================================${NC}"
echo ""
echo "GoobyDesk will be accessible on http://127.0.0.1:8000"
echo ""
echo "Next steps:"
echo "1. Review and edit configuration files in ${TARGET_DIR}/prod_data/"
echo "2. Edit ${TARGET_DIR}/.env as root and configure your secrets."
echo "3. Start the service: sudo systemctl start goobydesk.service"
echo "4. Check status: sudo systemctl status goobydesk.service"
echo "5. View logs: sudo journalctl -u goobydesk.service -f"
echo "7. Tail logfile: tail -n 25 ${LOGFILE}"
echo ""
echo -e "${GREEN}=============================================${NC}"