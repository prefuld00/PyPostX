#!/usr/bin/env bash
# qbit-hardlink.sh — ruTorrent Autotools AutoMove→Hardlink equivalent for qBittorrent
# Invoked by qBittorrent on "Run external program on torrent completion" with: "%N" "%L" "%F"
#
# Destination:  BASE_TARGET_DIR/<release_name>/…  (full torrent contents: mkv, nfo, …)
# Source:       torrent content path from qBittorrent (%F) — not configured in this script
# Hardlinks only (same filesystem). Never modifies source data / seeding integrity.
set -euo pipefail
IFS=$'\n\t'

# =============================================================================
# Set this only: base destination (no category/group segment)
# Result:  BASE_TARGET_DIR/<release_name>/file.mkv, .nfo, …
# Point this at PyPostX monitor_dir (or a category subfolder under it).
# =============================================================================
BASE_TARGET_DIR="/path/usenet_upload"

# Internal paths (must be writable by the qBittorrent user)
LOG_FILE="/var/log/qbit-hardlink.log"
LOCK_FILE="/var/lock/qbit-hardlink.lock"
# Seconds to wait for files under %F (incomplete → complete move)
CONTENT_WAIT_SECS="${CONTENT_WAIT_SECS:-120}"

# =============================================================================
# Internals
# =============================================================================
readonly SCRIPT_NAME="$(basename -- "${0}")"
readonly SCRIPT_VERSION="1.3.0"

_ts() { date '+%Y-%m-%d %H:%M:%S'; }

log() {
  local level="$1"
  shift
  local line
  line="[$(_ts)] [${level}] $*"
  # stderr always; file if writable (flock for concurrent completions)
  printf '%s\n' "${line}" >&2
  if [[ -w "${LOG_FILE}" ]] || [[ -w "$(dirname -- "${LOG_FILE}")" ]]; then
    (
      flock -w 5 9 || true
      printf '%s\n' "${line}" >> "${LOG_FILE}"
    ) 9>>"${LOG_FILE}" 2>/dev/null || true
  fi
}

die() {
  log "ERROR" "$1"
  exit "${2:-1}"
}

# Strip CR; forbid empty, ".", "..", and any slash or NUL. Leading dashes →
# prefixed underscore so mkdir/ln never treat the name as an option.
sanitize_path_component() {
  local raw="${1:-}"
  # shellcheck disable=SC2001
  raw="$(printf '%s' "${raw}" | tr -d '\000\r')"
  raw="${raw#"${raw%%[![:space:]]*}"}"
  raw="${raw%"${raw##*[![:space:]]}"}"
  if [[ -z "${raw}" || "${raw}" == "." || "${raw}" == ".." ]]; then
    printf '%s' ""
    return 0
  fi
  # Replace / and \ with underscore (title must be a single path segment)
  raw="${raw//\//_}"
  raw="${raw//\\/_}"
  # Leading dash → option-injection shield
  if [[ "${raw}" == -* ]]; then
    raw="_${raw}"
  fi
  printf '%s' "${raw}"
}

same_device() {
  local a="$1" b="$2"
  local da db
  da="$(stat -c '%d' -- "${a}")" || return 1
  db="$(stat -c '%d' -- "${b}")" || return 1
  [[ "${da}" == "${db}" ]]
}

inode_of() {
  stat -c '%i' -- "$1" 2>/dev/null || printf '%s' ""
}

count_regular_files() {
  local root="$1"
  find -P "${root}" -type f ! -type l -print0 2>/dev/null \
    | tr -cd '\0' | wc -c
}

# Wait until path exists; for directories also wait until at least one regular file
# appears (qBittorrent often creates the dest dir before finishing the move).
wait_for_content() {
  local path="$1"
  local waited=0

  while [[ ! -e "${path}" && "${waited}" -lt "${CONTENT_WAIT_SECS}" ]]; do
    sleep 1
    waited=$((waited + 1))
  done
  [[ -e "${path}" ]] || die "Content path does not exist after ${CONTENT_WAIT_SECS}s: ${path}" 1

  if [[ -d "${path}" && ! -L "${path}" ]]; then
    local n
    n="$(count_regular_files "${path}")"
    while [[ "${n}" -eq 0 && "${waited}" -lt "${CONTENT_WAIT_SECS}" ]]; do
      log "INFO" "Waiting for files under ${path} (${waited}s/${CONTENT_WAIT_SECS}s)…"
      sleep 2
      waited=$((waited + 2))
      n="$(count_regular_files "${path}")"
    done
    if [[ "${n}" -eq 0 ]]; then
      die "Source directory still has 0 regular files after ${CONTENT_WAIT_SECS}s: ${path} (check incomplete-move / permissions / %F)" 1
    fi
    log "INFO" "Source ready: ${n} regular file(s) under ${path} (waited ${waited}s)"
  fi
}

ensure_dir() {
  local d="$1"
  mkdir -p -- "${d}" || die "mkdir failed: ${d}" 2
}

# Hardlink one regular file; idempotent if destination already same inode.
hardlink_file() {
  local src="$1" dest="$2"
  local dest_dir

  if [[ ! -e "${src}" ]]; then
    log "WARN" "Source vanished (race?): ${src}"
    return 1
  fi
  if [[ ! -f "${src}" ]]; then
    log "WARN" "Not a regular file (skip): ${src}"
    return 1
  fi
  if [[ -L "${src}" ]]; then
    log "WARN" "Refusing symlink source: ${src}"
    return 1
  fi

  dest_dir="$(dirname -- "${dest}")"
  ensure_dir "${dest_dir}"

  if [[ -e "${dest}" || -L "${dest}" ]]; then
    local si di
    si="$(inode_of "${src}")"
    di="$(inode_of "${dest}")"
    if [[ -n "${si}" && "${si}" == "${di}" ]]; then
      log "OK" "Already hardlinked (inode ${si}): ${dest}"
      return 0
    fi
    log "WARN" "Destination exists with different inode — replacing link: ${dest}"
  fi

  if ! same_device "${src}" "${dest_dir}"; then
    die "EXDEV: source and target on different devices — hardlink impossible. src_dev=$(stat -c '%d' -- "${src}" 2>/dev/null || echo '?') dir_dev=$(stat -c '%d' -- "${dest_dir}" 2>/dev/null || echo '?') src=${src} dest_dir=${dest_dir}. Fix: put BASE_TARGET_DIR on the SAME filesystem/mount as the qBittorrent download path." 3
  fi

  if ln -f -- "${src}" "${dest}"; then
    log "OK" "ln ${src} -> ${dest} (inode $(inode_of "${dest}"))"
    return 0
  fi
  die "ln failed: ${src} -> ${dest}" 4
}

# Single-file torrent: place the file under the release folder using its original name.
hardlink_single_file() {
  local src="$1" dest_dir="$2"
  local base dest
  base="$(basename -- "${src}")"
  dest="${dest_dir}/${base}"
  hardlink_file "${src}" "${dest}"
}

# Strip trailing slashes (but keep "/" as-is). Needed so relative-path stripping works.
normalize_dir() {
  local p="${1:-}"
  while [[ "${p}" == */ && "${p}" != "/" ]]; do
    p="${p%/}"
  done
  printf '%s' "${p}"
}

# Relative path of $2 under $1 (any depth). Prefers GNU realpath; falls back to prefix strip.
relpath_under() {
  local root="$1" path="$2"
  local rel
  if rel="$(realpath -s --relative-base="${root}" -- "${path}" 2>/dev/null)" \
     && [[ -n "${rel}" && "${rel}" != /* ]]; then
    printf '%s' "${rel}"
    return 0
  fi
  rel="${path#"${root}"/}"
  if [[ "${rel}" == "${path}" || -z "${rel}" ]]; then
    return 1
  fi
  printf '%s' "${rel}"
}

# Mirror entire directory tree via hardlinks — unlimited nesting.
# Empty directories are recreated; every regular file at any depth is hardlinked.
hardlink_tree() {
  local src_root dest_root
  src_root="$(normalize_dir "$1")"
  dest_root="$(normalize_dir "$2")"
  local src_path rel dest_path
  local linked=0 failed=0 found=0 dirs=0
  local find_err
  find_err="$(mktemp)"

  ensure_dir "${dest_root}"
  log "INFO" "Recursive hardlink (any depth): ${src_root}/ → ${dest_root}/"

  # 1) Create all directories at any depth (including empty ones)
  while IFS= read -r -d '' src_path; do
    rel="$(relpath_under "${src_root}" "${src_path}")" || continue
    [[ -z "${rel}" || "${rel}" == "." ]] && continue
    ensure_dir "${dest_root}/${rel}"
    dirs=$((dirs + 1))
  done < <(find -P "${src_root}" -mindepth 1 -type d -print0 2>"${find_err}")

  # 2) Hardlink all regular files at any depth (do not follow symlinks)
  while IFS= read -r -d '' src_path; do
    found=$((found + 1))
    if ! rel="$(relpath_under "${src_root}" "${src_path}")"; then
      log "WARN" "Could not compute relative path for: ${src_path}"
      failed=$((failed + 1))
      continue
    fi
    dest_path="${dest_root}/${rel}"
    if hardlink_file "${src_path}" "${dest_path}"; then
      linked=$((linked + 1))
    else
      failed=$((failed + 1))
    fi
  done < <(find -P "${src_root}" -type f ! -type l -print0 2>>"${find_err}")

  if [[ -s "${find_err}" ]]; then
    log "WARN" "find stderr: $(tr '\n' ' ' < "${find_err}")"
  fi
  rm -f -- "${find_err}"

  log "INFO" "Tree done: dirs=${dirs} found=${found} linked=${linked} failed=${failed} root=${src_root}"

  if [[ "${found}" -eq 0 ]]; then
    die "No regular files found under source (empty hardlink target would remain): ${src_root}" 1
  fi
  [[ "${failed}" -eq 0 ]] || return 1
  return 0
}

acquire_lock() {
  mkdir -p -- "$(dirname -- "${LOCK_FILE}")" 2>/dev/null || true
  exec 8>"${LOCK_FILE}"
  # Serialize concurrent completion hooks (same or different torrents)
  flock -w 120 8 || die "Could not acquire lock ${LOCK_FILE}" 10
}

usage() {
  cat <<EOF
${SCRIPT_NAME} v${SCRIPT_VERSION}

qBittorrent (Options → Downloads → Run external program on torrent completion):
  /path/to/PyPostX/scripts/qbit-hardlink.sh "%N" "%L" "%F"

Passed by qBittorrent (do not hard-code these in the script):
  %N  Torrent name
  %L  Category (ignored; kept for qBittorrent argument compatibility)
  %F  Torrent content path (file or folder) = hardlink source

Set only in this script:
  BASE_TARGET_DIR=${BASE_TARGET_DIR}

Destination layout:
  ${BASE_TARGET_DIR}/<release_name>/…
    → full torrent contents (video, nfo, samples, subfolders, …)

The source folder tree is mirrored recursively at any depth
(folder/subfolder/… — no depth limit).

IMPORTANT: BASE_TARGET_DIR and the qBittorrent download path MUST be on the
same filesystem/mount — otherwise hardlinks are impossible (EXDEV).

Log: ${LOG_FILE}
EOF
}

main() {
  if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
  fi

  local torrent_name="${1:-}"
  local category_raw="${2:-}"
  local content_path="${3:-}"

  # Create base early so log/lock can be written
  mkdir -p -- "${BASE_TARGET_DIR}" 2>/dev/null || true
  mkdir -p -- "$(dirname -- "${LOG_FILE}")" 2>/dev/null || true
  touch -- "${LOG_FILE}" 2>/dev/null || true

  acquire_lock

  log "INFO" "=== ${SCRIPT_NAME} v${SCRIPT_VERSION} start pid=$$ ==="
  log "INFO" "raw name=${torrent_name@Q} cat=${category_raw@Q} content=${content_path@Q}"
  log "INFO" "argc=$# BASE_TARGET_DIR=${BASE_TARGET_DIR}"

  # Older qBittorrent builds drop empty "%L" → arguments shift
  if [[ -z "${content_path}" && -n "${category_raw}" && -e "${category_raw}" ]]; then
    log "WARN" "content_path empty but arg2 exists on disk — likely empty %L was dropped by qBittorrent; treating arg2 as %F"
    content_path="${category_raw}"
    category_raw=""
  fi

  [[ -n "${torrent_name}" ]] || die "Missing %N (torrent name)" 1
  [[ -n "${content_path}" ]] || die "Missing %F (content path). qBittorrent command must be: ${SCRIPT_NAME} \"%N\" \"%L\" \"%F\"" 1

  wait_for_content "${content_path}"

  # %L/category is intentionally unused for the destination path
  if [[ -n "${category_raw}" ]]; then
    log "INFO" "Ignoring category %L=${category_raw@Q} (fixed target dir)"
  fi

  local title
  title="$(sanitize_path_component "${torrent_name}")"
  [[ -n "${title}" ]] || die "Torrent name sanitized to empty" 1

  ensure_dir "${BASE_TARGET_DIR}"

  # Always: BASE_TARGET_DIR/<release_name>/… with full torrent contents
  local dest_root="${BASE_TARGET_DIR}/${title}"
  ensure_dir "${dest_root}"
  log "INFO" "target_dir=${dest_root}"

  # Early device check (before an empty dest tree is created)
  if ! same_device "${content_path}" "${BASE_TARGET_DIR}"; then
    die "EXDEV: download path and BASE_TARGET_DIR are on different devices (hardlink impossible). src_dev=$(stat -c '%d' -- "${content_path}") base_dev=$(stat -c '%d' -- "${BASE_TARGET_DIR}") src=${content_path} base=${BASE_TARGET_DIR}. Put hardlink target on the same mount as downloads." 3
  fi

  if [[ -f "${content_path}" && ! -d "${content_path}" ]]; then
    # Case A: single-file → file into the release folder
    log "INFO" "Mode=single-file src=%F → ${dest_root}/"
    hardlink_single_file "${content_path}" "${dest_root}"
  elif [[ -d "${content_path}" ]]; then
    # Case B: multi-file → entire tree (mkv, nfo, …) into the release folder
    log "INFO" "Mode=directory-tree src=%F → ${dest_root}/"
    hardlink_tree "${content_path}" "${dest_root}"
  else
    die "Content path is neither regular file nor directory: ${content_path}" 1
  fi

  log "INFO" "=== success ==="
  exit 0
}

main "$@"
