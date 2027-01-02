#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="1.4.0"
if [[ -f "${SCRIPT_DIR}/VERSION" ]]; then
    VERSION="$(tr -d '[:space:]' < "${SCRIPT_DIR}/VERSION")"
fi

# Default paths (override via environment variables or CLI flags)
SRC_DIR="${BACKUP_SRC_DIR:-$HOME/Pictures/Sortiert}"
NAS_DEST="${BACKUP_NAS_DEST:-/Volumes/photo}"
HDD_DEST="${BACKUP_HDD_DEST:-/Volumes/BackupHDD/Fotos}"
DRY_RUN=0
LOG_FILE=""

print_usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS] (v${VERSION})

Synchronizes sorted photo/video archives to Synology NAS and an external HDD
using rsync (--ignore-existing --checksum --exclude '.DS_Store').

Empfehlung: Beim ersten Testlauf immer mit --dry-run starten!

Options:
  -s, --source DIR     Source directory (default: $SRC_DIR)
      --nas DIR        Synology NAS destination (default: $NAS_DEST; use 'none' or '' to skip)
      --hdd DIR        External HDD destination (default: $HDD_DEST; use 'none' or '' to skip)
  -n, --dry-run        Simulate rsync without writing any files (recommended for first run)
  -l, --log-file FILE  Append log output to FILE
  -V, --version        Show version number and exit
  -h, --help           Show this help message and exit

Environment overrides:
  BACKUP_SRC_DIR, BACKUP_NAS_DEST, BACKUP_HDD_DEST

Examples:
  $(basename "$0") --dry-run --source ~/Pictures/Sortiert
  $(basename "$0") --source ~/Pictures/Sortiert --nas /Volumes/photo --hdd /Volumes/BackupHDD/Fotos
  $(basename "$0") --dry-run --source ~/Pictures/Sortiert --nas /Volumes/photo --hdd none
EOF
}

log_msg() {
    local line
    line="$(date '+%Y-%m-%d %H:%M:%S') - $*"
    printf '%s\n' "$line"
    if [[ -n "$LOG_FILE" ]]; then
        printf '%s\n' "$line" >> "$LOG_FILE"
    fi
}

is_skipped_target() {
    local target="$1"
    [[ -z "$target" || "$target" == "none" || "$target" == "NONE" ]]
}

# Verify that the destination sits on a mounted volume (not an empty local dir).
# Fails closed (returns 1) if stat fails or device IDs match the parent mount root.
is_mounted_volume() {
    local dest="$1"
    local normalized="${dest%/}"

    if [[ -z "$normalized" ]]; then
        return 1
    fi

    if [[ "$normalized" == /Volumes/* ]]; then
        local rest="${normalized#/Volumes/}"
        local vol_name="${rest%%/*}"
        local vol_root="/Volumes/${vol_name}"

        if [[ -z "$vol_name" || ! -d "$vol_root" ]]; then
            log_msg "ERROR: Volume mount point does not exist: $vol_root"
            return 1
        fi

        local volumes_dev vol_dev
        volumes_dev="$(stat -f '%d' /Volumes 2>/dev/null || true)"
        vol_dev="$(stat -f '%d' "$vol_root" 2>/dev/null || true)"

        if [[ -z "$volumes_dev" || -z "$vol_dev" ]]; then
            log_msg "ERROR: Could not verify mount status for $vol_root (stat failed)"
            return 1
        fi

        if [[ "$vol_dev" == "$volumes_dev" ]]; then
            log_msg "ERROR: $vol_root shares device ID with /Volumes (NOT mounted — refusing to write locally!)"
            return 1
        fi
    else
        if [[ ! -d "$normalized" ]]; then
            log_msg "ERROR: Destination directory does not exist: $normalized"
            return 1
        fi

        local root_dev dest_dev
        root_dev="$(stat -f '%d' / 2>/dev/null || true)"
        dest_dev="$(stat -f '%d' "$normalized" 2>/dev/null || true)"

        if [[ -z "$root_dev" || -z "$dest_dev" ]]; then
            log_msg "ERROR: Could not verify mount status for $normalized (stat failed)"
            return 1
        fi

        if [[ "$dest_dev" == "$root_dev" ]]; then
            log_msg "ERROR: $normalized is on the root volume '/' (NOT a separate mounted volume)"
            return 1
        fi
    fi

    if [[ ! -d "$normalized" ]]; then
        log_msg "ERROR: Target directory does not exist on mounted volume: $normalized"
        return 1
    fi

    return 0
}

# Parse CLI arguments
while [[ $# -gt 0 ]]; do
    case "$1" in
        -s|--source)
            [[ $# -ge 2 ]] || { echo "Error: $1 requires a directory argument" >&2; exit 2; }
            SRC_DIR="$2"
            shift 2
            ;;
        --nas)
            [[ $# -ge 2 ]] || { echo "Error: $1 requires a directory argument" >&2; exit 2; }
            NAS_DEST="$2"
            shift 2
            ;;
        --hdd)
            [[ $# -ge 2 ]] || { echo "Error: $1 requires a directory argument" >&2; exit 2; }
            HDD_DEST="$2"
            shift 2
            ;;
        -n|--dry-run)
            DRY_RUN=1
            shift
            ;;
        -l|--log-file)
            [[ $# -ge 2 ]] || { echo "Error: $1 requires a file path argument" >&2; exit 2; }
            LOG_FILE="$2"
            shift 2
            ;;
        -V|--version)
            echo "$(basename "$0") ${VERSION}"
            exit 0
            ;;
        -h|--help)
            print_usage
            exit 0
            ;;
        *)
            echo "Error: Unknown option: $1" >&2
            print_usage >&2
            exit 2
            ;;
    esac
done

# Ensure log directory exists if logging is enabled
if [[ -n "$LOG_FILE" ]]; then
    mkdir -p "$(dirname "$LOG_FILE")"
fi

if ! command -v rsync >/dev/null 2>&1; then
    log_msg "ERROR: rsync not found in PATH"
    exit 1
fi

if [[ ! -d "$SRC_DIR" ]]; then
    log_msg "ERROR: Source directory does not exist: $SRC_DIR"
    exit 1
fi

# Build targets list (compatible with macOS bash 3.2)
TARGET_LABELS=()
TARGET_PATHS=()

if ! is_skipped_target "$NAS_DEST"; then
    TARGET_LABELS+=("Synology NAS")
    TARGET_PATHS+=("$NAS_DEST")
fi
if ! is_skipped_target "$HDD_DEST"; then
    TARGET_LABELS+=("External HDD")
    TARGET_PATHS+=("$HDD_DEST")
fi

if [[ ${#TARGET_PATHS[@]} -eq 0 ]]; then
    log_msg "ERROR: No backup destinations configured (both --nas and --hdd skipped)."
    exit 1
fi

RSYNC_ARGS=(-avh --ignore-existing --checksum --exclude '.DS_Store')
if [[ "$DRY_RUN" -eq 1 ]]; then
    RSYNC_ARGS+=(--dry-run)
fi

log_msg "============================================================"
log_msg "Photo Backup Sync v${VERSION} - Starting"
log_msg "Source: $SRC_DIR"
log_msg "Dry run: $([[ "$DRY_RUN" -eq 1 ]] && echo "yes" || echo "no")"
if [[ -n "$LOG_FILE" ]]; then
    log_msg "Log file: $LOG_FILE"
fi
log_msg "============================================================"

SUMMARY_LINES=()
OVERALL_EXIT=0

i=0
while [[ $i -lt ${#TARGET_PATHS[@]} ]]; do
    label="${TARGET_LABELS[$i]}"
    dest="${TARGET_PATHS[$i]}"
    i=$((i + 1))

    log_msg "------------------------------------------------------------"
    log_msg "Target: $label ($dest)"

    if ! is_mounted_volume "$dest"; then
        log_msg "SKIPPED: $label ($dest) is not mounted."
        SUMMARY_LINES+=("  $label ($dest): SKIPPED (not mounted)")
        OVERALL_EXIT=1
        continue
    fi

    if [[ "$DRY_RUN" -eq 1 ]]; then
        log_msg "Running: rsync -avh --ignore-existing --checksum --exclude '.DS_Store' --dry-run ${SRC_DIR%/}/ ${dest%/}/"
    else
        log_msg "Running: rsync -avh --ignore-existing --checksum --exclude '.DS_Store' ${SRC_DIR%/}/ ${dest%/}/"
    fi

    set +e
    if [[ -n "$LOG_FILE" ]]; then
        rsync "${RSYNC_ARGS[@]}" "${SRC_DIR%/}/" "${dest%/}/" 2>&1 | tee -a "$LOG_FILE"
        rsync_status=${PIPESTATUS[0]}
    else
        rsync "${RSYNC_ARGS[@]}" "${SRC_DIR%/}/" "${dest%/}/"
        rsync_status=$?
    fi
    set -e

    if [[ "$rsync_status" -eq 0 ]]; then
        if [[ "$DRY_RUN" -eq 1 ]]; then
            log_msg "DRY-RUN OK: $label ($dest)"
            SUMMARY_LINES+=("  $label ($dest): DRY-RUN OK")
        else
            log_msg "OK: $label ($dest)"
            SUMMARY_LINES+=("  $label ($dest): OK")
        fi
    else
        log_msg "FAILED: $label ($dest) (rsync exit code $rsync_status)"
        SUMMARY_LINES+=("  $label ($dest): FAILED (exit $rsync_status)")
        OVERALL_EXIT=1
    fi
done

log_msg "============================================================"
log_msg "Backup Sync - Summary:"
for summary_line in "${SUMMARY_LINES[@]}"; do
    log_msg "$summary_line"
done
log_msg "============================================================"

exit "$OVERALL_EXIT"
