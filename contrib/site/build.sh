#!/usr/bin/env bash
set -euo pipefail

BARE_REPO="${BARE_REPO:-/repo/content.git}"
OUTPUT_DIR="${OUTPUT_DIR:-/output}"
POLL_MINUTES="${POLL_MINUTES:-5}"
QUARTZ_CLI="${QUARTZ_CLI:-/opt/quartz/quartz/bootstrap-cli.mjs}"
KB_EXPORT_CLI="${KB_EXPORT_CLI:-kb}"
BUILD_ONCE="${BUILD_ONCE:-0}"

if [[ ! "$POLL_MINUTES" =~ ^[0-9]+([.][0-9]+)?$ ]] || \
    ! awk -v value="$POLL_MINUTES" 'BEGIN { exit !(value + 0 > 0) }'; then
    printf 'builder: POLL_MINUTES must be a positive number, got %s\n' "$POLL_MINUTES" >&2
    exit 2
fi
if [[ ! -d "$BARE_REPO" ]]; then
    printf 'builder: bare Git directory does not exist: %s\n' "$BARE_REPO" >&2
    exit 2
fi

mkdir -p "$OUTPUT_DIR/builds" "$OUTPUT_DIR/.state"
exec {lock_fd}>"$OUTPUT_DIR/.builder.lock"
if ! flock -n "$lock_fd"; then
    printf 'builder: another builder process holds the output lock\n' >&2
    exit 1
fi

stopping=0
sleep_pid=""
temporary_directory=""
staging_directory=""
temporary_status=""
temporary_link=""
state_temporary=""

cleanup() {
    if [[ -n "$sleep_pid" ]]; then
        kill "$sleep_pid" 2>/dev/null || true
        wait "$sleep_pid" 2>/dev/null || true
    fi
    if [[ -n "$temporary_directory" ]]; then
        rm -rf -- "$temporary_directory"
    fi
    if [[ -n "$staging_directory" ]]; then
        rm -rf -- "$staging_directory"
    fi
    if [[ -n "$temporary_status" ]]; then
        rm -f -- "$temporary_status"
    fi
    if [[ -n "$temporary_link" ]]; then
        rm -f -- "$temporary_link"
    fi
    if [[ -n "$state_temporary" ]]; then
        rm -f -- "$state_temporary"
    fi
}

request_stop() {
    stopping=1
    if [[ -n "$sleep_pid" ]]; then
        kill "$sleep_pid" 2>/dev/null || true
    fi
}

trap cleanup EXIT
trap request_stop TERM INT

timestamp() {
    date -u '+%Y-%m-%dT%H:%M:%SZ'
}

log() {
    printf '[%s] %s\n' "$(timestamp)" "$*"
}

write_status() {
    local heading="$1"
    local details_file="$2"
    temporary_status="$OUTPUT_DIR/.status.$$"

    STATUS_HEADING="$heading" python3 -c '
import html
import os
import sys

heading = html.escape(os.environ["STATUS_HEADING"])
details = html.escape(sys.stdin.read())
print("<!doctype html>")
print("<html lang=\"en\"><meta charset=\"utf-8\">")
print("<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">")
print(f"<title>{heading} | Knowledge Base</title>")
print("<main><h1>Builder status</h1>")
print(f"<h2>{heading}</h2><pre>{details}</pre></main></html>")
' <"$details_file" >"$temporary_status"
    chmod 0644 "$temporary_status"
    mv -fT -- "$temporary_status" "$OUTPUT_DIR/status.html"
    temporary_status=""
}

bare_git() {
    git --git-dir="$BARE_REPO" "$@"
}

current_head() {
    bare_git rev-parse --verify HEAD 2>/dev/null || true
}

last_built_commit() {
    local state_file="$OUTPUT_DIR/.state/last-built-commit"
    if [[ -f "$state_file" ]]; then
        cat "$state_file"
    fi
}

append_report() {
    local label="$1"
    local report_file="$2"
    {
        printf '%s\n' "$label"
        cat "$report_file"
        printf '\n'
    } >>"$temporary_directory/status.txt"
}

archive_head() {
    local commit="$1"
    local archive_directory="$2"
    local archive_log="$3"
    local path
    local archive_paths=()

    for path in knowledge sources questions/open; do
        if bare_git cat-file -e "$commit:$path" 2>/dev/null; then
            archive_paths+=("$path")
        fi
    done
    if (( ${#archive_paths[@]} == 0 )); then
        printf 'builder: no publishable content paths exist in %s\n' "$commit" >"$archive_log"
        return 1
    fi
    if ! bare_git archive "$commit" "${archive_paths[@]}" 2>"$archive_log" \
        | tar -xf - -C "$archive_directory" 2>>"$archive_log"; then
        return 1
    fi
}

publish_failed_status() {
    local heading="$1"
    local failure_file="$2"
    append_report 'Build failure' "$failure_file"
    write_status "$heading" "$temporary_directory/status.txt"
    log "$heading; keeping the previously served site"
}

restore_current_link() {
    local previous_target="$1"

    if [[ -z "$previous_target" ]]; then
        rm -f -- "$OUTPUT_DIR/current"
        return
    fi
    temporary_link="$OUTPUT_DIR/.restore.$$"
    if ln -s "$previous_target" "$temporary_link" && \
        mv -Tf -- "$temporary_link" "$OUTPUT_DIR/current"; then
        temporary_link=""
        return 0
    fi
    rm -f -- "$temporary_link"
    temporary_link=""
    return 1
}

build_commit() {
    local commit="$1"
    local previous_commit
    local build_id
    local export_directory
    local archive_directory
    local final_directory
    local previous_target=""
    local lint_log
    local records_log
    local archive_log
    local export_log
    local quartz_log
    local lint_status=0
    local records_status=0

    temporary_directory="$(mktemp -d)"
    : >"$temporary_directory/status.txt"
    export_directory="$temporary_directory/export"
    archive_directory="$temporary_directory/archive"
    lint_log="$temporary_directory/lint.txt"
    records_log="$temporary_directory/records.txt"
    archive_log="$temporary_directory/archive.txt"
    export_log="$temporary_directory/export.txt"
    quartz_log="$temporary_directory/quartz.txt"
    mkdir "$export_directory" "$archive_directory"

    previous_commit="$(last_built_commit)"
    if [[ -z "$previous_commit" ]]; then
        printf 'First successful build; no previous V5 baseline.\n' >"$records_log"
    elif ! bare_git merge-base --is-ancestor "$previous_commit" "$commit"; then
        printf 'Skipped V5: previous commit %s is no longer in this branch history.\n' \
            "$previous_commit" >"$records_log"
    else
        if kb lint --records-since "$previous_commit" --git-dir "$BARE_REPO" >"$records_log" 2>&1; then
            records_status=0
        else
            records_status=$?
        fi
        if (( records_status != 0 )); then
            log "V5 reported findings or could not complete (exit $records_status)"
        fi
    fi

    if ! archive_head "$commit" "$archive_directory" "$archive_log"; then
        append_report 'V5 source-record check' "$records_log"
        publish_failed_status 'Export failed' "$archive_log"
        rm -rf -- "$temporary_directory"
        temporary_directory=""
        return 1
    fi

    if KB_CONTENT="$archive_directory" kb lint --strict >"$lint_log" 2>&1; then
        lint_status=0
    else
        lint_status=$?
    fi
    append_report 'kb lint --strict (non-blocking during migration)' "$lint_log"
    append_report 'V5 source-record check (non-blocking)' "$records_log"
    if (( lint_status != 0 )); then
        log "kb lint --strict reported findings (exit $lint_status); publishing continues"
    fi

    if ! KB_CONTENT="$archive_directory" "$KB_EXPORT_CLI" export \
        "$export_directory" --git-dir "$BARE_REPO" \
        >"$export_log" 2>&1; then
        publish_failed_status 'Export failed' "$export_log"
        rm -rf -- "$temporary_directory"
        temporary_directory=""
        return 1
    fi
    printf '\n[Build status](/status.html)\n' >>"$export_directory/index.md"

    build_id="${commit}-$(date -u '+%Y%m%dT%H%M%S')-$$-$RANDOM"
    staging_directory="$OUTPUT_DIR/.stage-$build_id"
    final_directory="$OUTPUT_DIR/builds/$build_id"
    mkdir "$staging_directory"
    if ! "$QUARTZ_CLI" build --directory "$export_directory" --output "$staging_directory" \
        >"$quartz_log" 2>&1; then
        publish_failed_status 'Quartz build failed' "$quartz_log"
        rm -rf -- "$staging_directory" "$temporary_directory"
        staging_directory=""
        temporary_directory=""
        return 1
    fi

    if [[ -L "$OUTPUT_DIR/current" ]]; then
        previous_target="$(readlink "$OUTPUT_DIR/current")"
    fi
    if ! mv -T -- "$staging_directory" "$final_directory"; then
        printf 'builder: cannot move Quartz output into the build directory\n' >"$quartz_log"
        publish_failed_status 'Quartz output install failed' "$quartz_log"
        rm -rf -- "$staging_directory" "$temporary_directory"
        staging_directory=""
        temporary_directory=""
        return 1
    fi
    staging_directory=""
    temporary_link="$OUTPUT_DIR/.current.$$"
    if ! ln -s "builds/$build_id" "$temporary_link" || \
        ! mv -Tf -- "$temporary_link" "$OUTPUT_DIR/current"; then
        printf 'builder: cannot atomically replace the current site link\n' >"$quartz_log"
        publish_failed_status 'Site swap failed' "$quartz_log"
        rm -rf -- "$final_directory" "$temporary_directory"
        rm -f -- "$temporary_link"
        temporary_link=""
        temporary_directory=""
        return 1
    fi
    temporary_link=""

    state_temporary="$OUTPUT_DIR/.state/.last-built-commit.$$"
    if ! printf '%s\n' "$commit" >"$state_temporary" || \
        ! mv -fT -- "$state_temporary" "$OUTPUT_DIR/.state/last-built-commit"; then
        printf 'builder: cannot persist the last built commit\n' >"$quartz_log"
        if restore_current_link "$previous_target"; then
            rm -rf -- "$final_directory"
        else
            log 'could not restore the previous current link after a state update failure'
        fi
        publish_failed_status 'Build state update failed' "$quartz_log"
        rm -rf -- "$temporary_directory"
        rm -f -- "$state_temporary"
        state_temporary=""
        temporary_directory=""
        return 1
    fi
    state_temporary=""
    write_status "Published commit $commit" "$temporary_directory/status.txt"

    local build_directory
    for build_directory in "$OUTPUT_DIR"/builds/*; do
        [[ -d "$build_directory" ]] || continue
        if [[ "builds/$(basename "$build_directory")" != "builds/$build_id" \
            && "builds/$(basename "$build_directory")" != "$previous_target" ]]; then
            rm -rf -- "$build_directory"
        fi
    done

    log "published $commit"
    rm -rf -- "$temporary_directory"
    temporary_directory=""
}

while (( stopping == 0 )); do
    head_commit="$(current_head)"
    if [[ -z "$head_commit" ]]; then
        log 'bare repository has an unborn HEAD; waiting'
    else
        built_commit="$(last_built_commit)"
        if [[ "$head_commit" == "$built_commit" && -L "$OUTPUT_DIR/current" \
            && -d "$OUTPUT_DIR/current" ]]; then
            log "HEAD unchanged at $head_commit"
        else
            if [[ -z "$built_commit" ]]; then
                log "no previous build; building $head_commit"
            else
                log "HEAD changed from $built_commit to $head_commit"
            fi
            build_commit "$head_commit" || true
        fi
    fi

    if [[ "$BUILD_ONCE" == 1 ]]; then
        break
    fi
    sleep "${POLL_MINUTES}m" &
    sleep_pid=$!
    wait "$sleep_pid" || true
    sleep_pid=""
done
