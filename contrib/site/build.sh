#!/usr/bin/env bash
set -euo pipefail

# SC2310 directives mark helper calls whose status is intentionally inspected.

BARE_REPO="${BARE_REPO:-/repo/content.git}"
OUTPUT_DIR="${OUTPUT_DIR:-/output}"
POLL_MINUTES="${POLL_MINUTES:-5}"
SITE_BASE_URL="${SITE_BASE_URL:-}"
QUARTZ_CLI="${QUARTZ_CLI:-/opt/quartz/quartz/bootstrap-cli.mjs}"
KB_EXPORT_CLI="${KB_EXPORT_CLI:-kb}"
BUILD_ONCE="${BUILD_ONCE:-0}"

if [[ ! "$POLL_MINUTES" =~ ^[0-9]+([.][0-9]+)?$ ]] || \
    ! awk -v value="$POLL_MINUTES" 'BEGIN { exit !(value + 0 > 0) }'; then
    printf 'builder: POLL_MINUTES must be a positive number, got %s\n' "$POLL_MINUTES" >&2
    exit 2
fi
if [[ -z "$SITE_BASE_URL" ]]; then
    printf 'builder: SITE_BASE_URL is required\n' >&2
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
if ! find "$OUTPUT_DIR" -mindepth 1 -maxdepth 1 -type d -name '.stage-*' \
    -exec rm -rf -- {} +; then
    printf 'builder: cannot remove stale staging directories\n' >&2
    exit 1
fi
if ! find /tmp -mindepth 1 -maxdepth 1 -type d -name 'kb-site-build.*' \
    -exec rm -rf -- {} +; then
    printf 'builder: cannot remove stale temporary directories\n' >&2
    exit 1
fi
if ! find /tmp -mindepth 1 -maxdepth 1 -type d -name 'tmp.*' -exec rm -rf -- {} +; then
    printf 'builder: cannot remove stale temporary directories from older builds\n' >&2
    exit 1
fi

stopping=0
sleep_pid=""
step_pid=""
temporary_directory=""
staging_directory=""
temporary_status=""
temporary_link=""
state_temporary=""

cleanup() {
    if [[ -n "$step_pid" ]]; then
        kill -TERM "$step_pid" 2>/dev/null || true
        wait "$step_pid" 2>/dev/null || true
    fi
    if [[ -n "$sleep_pid" ]]; then
        kill "$sleep_pid" 2>/dev/null || true
        wait "$sleep_pid" 2>/dev/null || true
    fi
    if [[ -n "$temporary_directory" ]]; then
        if ! rm -rf -- "$temporary_directory"; then
            printf 'builder: cannot remove temporary directory %s\n' "$temporary_directory" >&2
        fi
    fi
    if [[ -n "$staging_directory" ]]; then
        if ! rm -rf -- "$staging_directory"; then
            printf 'builder: cannot remove staging directory %s\n' "$staging_directory" >&2
        fi
    fi
    if [[ -n "$temporary_status" ]]; then
        if ! rm -f -- "$temporary_status"; then
            printf 'builder: cannot remove temporary status file %s\n' "$temporary_status" >&2
        fi
    fi
    if [[ -n "$temporary_link" ]]; then
        if ! rm -f -- "$temporary_link"; then
            printf 'builder: cannot remove temporary link %s\n' "$temporary_link" >&2
        fi
    fi
    if [[ -n "$state_temporary" ]]; then
        if ! rm -f -- "$state_temporary"; then
            printf 'builder: cannot remove temporary state file %s\n' "$state_temporary" >&2
        fi
    fi
}

request_stop() {
    stopping=1
    if [[ -n "$step_pid" ]]; then
        kill -TERM "$step_pid" 2>/dev/null || true
    fi
    if [[ -n "$sleep_pid" ]]; then
        kill "$sleep_pid" 2>/dev/null || true
    fi
}

trap cleanup EXIT
trap request_stop TERM INT

log() {
    local current_time
    if ! current_time="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"; then
        printf 'builder: cannot read the current UTC time\n' >&2
        return 1
    fi
    printf '[%s] %s\n' "$current_time" "$*"
}

write_status() {
    local heading="$1"
    local details_file="$2"
    local commit="$3"
    local build_time

    if ! temporary_status="$(mktemp "$OUTPUT_DIR/.status.XXXXXX")"; then
        log 'cannot create a temporary status page'
        return 1
    fi

    if ! build_time="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"; then
        rm -f -- "$temporary_status"
        temporary_status=""
        log 'cannot read the current UTC time; previous status page remains in place'
        return 1
    fi

    if ! STATUS_HEADING="$heading" STATUS_COMMIT="$commit" \
        STATUS_BUILD_TIME="$build_time" python3 -c '
import html
import os
import sys

heading = html.escape(os.environ["STATUS_HEADING"])
commit = html.escape(os.environ["STATUS_COMMIT"])
build_time = html.escape(os.environ["STATUS_BUILD_TIME"])
details = html.escape(sys.stdin.read())
print("<!doctype html>")
print("<html lang=\"en\"><meta charset=\"utf-8\">")
print("<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">")
print(f"<title>{heading} | Knowledge Base</title>")
print("<main><h1>Builder status</h1>")
print(f"<p>Build time (UTC): {build_time}</p><p>Commit: {commit}</p>")
print(f"<h2>{heading}</h2><pre>{details}</pre></main></html>")
' <"$details_file" >"$temporary_status"; then
        rm -f -- "$temporary_status"
        temporary_status=""
        log 'cannot write status page; previous status page remains in place'
        return 1
    fi
    if ! chmod 0644 "$temporary_status" || [[ ! -s "$temporary_status" ]] || \
        ! grep -Fq '</main></html>' "$temporary_status"; then
        rm -f -- "$temporary_status"
        temporary_status=""
        log 'status page is empty or unreadable; previous status page remains in place'
        return 1
    fi
    if ! mv -fT -- "$temporary_status" "$OUTPUT_DIR/status.html"; then
        rm -f -- "$temporary_status"
        temporary_status=""
        log 'cannot install status page; previous status page remains in place'
        return 1
    fi
    temporary_status=""
}

bare_git() {
    git --git-dir="$BARE_REPO" "$@"
}

# Print HEAD's commit; print nothing for an unborn HEAD; fail when the repository is unreadable.
current_head() {
    local head
    local status=0
    head="$(bare_git rev-parse --verify --quiet HEAD)" || status=$?
    if (( status == 0 )); then
        printf '%s\n' "$head"
        return 0
    fi
    # rev-parse --quiet exits 1 for a missing ref and 128 for an unreadable repository.
    (( status == 1 ))
}

last_built_commit() {
    local state_file="$OUTPUT_DIR/.state/last-built-commit"
    if [[ -f "$state_file" ]]; then
        cat "$state_file"
    fi
}

last_failed_commit() {
    local state_file="$OUTPUT_DIR/.state/failed-commit"
    if [[ -f "$state_file" ]]; then
        cat "$state_file"
    fi
}

record_failed_commit() {
    local commit="$1"
    local failed_file="$OUTPUT_DIR/.state/.failed-commit.$$"

    if ! printf '%s\n' "$commit" >"$failed_file" || [[ ! -s "$failed_file" ]] || \
        ! mv -fT -- "$failed_file" "$OUTPUT_DIR/.state/failed-commit"; then
        rm -f -- "$failed_file"
        log "cannot record failed commit $commit"
        return 1
    fi
}

append_report() {
    local label="$1"
    local report_file="$2"
    {
        printf '%s\n' "$label" && cat "$report_file" && printf '\n'
    } >>"$temporary_directory/status.txt"
}

remove_build_temporary() {
    if [[ -z "$temporary_directory" ]]; then
        return 0
    fi
    if rm -rf -- "$temporary_directory"; then
        temporary_directory=""
    else
        log "cannot remove temporary build directory $temporary_directory; exit cleanup will retry"
    fi
    return 0
}

remove_staging_directory() {
    if [[ -z "$staging_directory" ]]; then
        return 0
    fi
    if rm -rf -- "$staging_directory"; then
        staging_directory=""
    else
        log "cannot remove staging directory $staging_directory; next start will retry cleanup"
    fi
    return 0
}

archive_head() {
    local commit="$1"
    local archive_directory="$2"
    local archive_log="$3"
    local path
    local archive_paths=()

    for path in knowledge sources questions/open; do
# shellcheck disable=SC2310
        if bare_git cat-file -e "$commit:$path" 2>/dev/null; then
            archive_paths+=("$path")
        fi
    done
    if (( ${#archive_paths[@]} == 0 )); then
        printf 'builder: no publishable content paths exist in %s\n' "$commit" >"$archive_log"
        return 1
    fi
# shellcheck disable=SC2310
    if ! bare_git archive "$commit" "${archive_paths[@]}" 2>"$archive_log" \
        | tar -xf - -C "$archive_directory" 2>>"$archive_log"; then
        return 1
    fi
}

publish_failed_status() {
    local heading="$1"
    local failure_file="$2"
    local commit="$3"
# shellcheck disable=SC2310
    if ! append_report 'Build failure' "$failure_file"; then
        log 'cannot append build failure details to the status report'
    fi
    # The failed-commit record keeps this page; later polls do not rewrite it.
    if ! printf 'The builder is skipping commit %s until HEAD changes; restart the builder to retry once.\n' \
        "$commit" >>"$temporary_directory/status.txt"; then
        log 'cannot append the failed-commit note to the status report'
    fi
# shellcheck disable=SC2310
    if ! write_status "$heading" "$temporary_directory/status.txt" "$commit"; then
        log 'build failure details were not written to the status page'
    fi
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
    local records_since=""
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
    local append_status
    local lint_status=0
    local records_status=0
    local export_status=0
    local quartz_status=0

    if ! temporary_directory="$(mktemp -d /tmp/kb-site-build.XXXXXX)"; then
        log 'cannot create a build temporary directory'
        return 1
    fi
    if ! : >"$temporary_directory/status.txt"; then
        log 'cannot initialize the build status report'
        remove_build_temporary
        return 1
    fi
    export_directory="$temporary_directory/export"
    archive_directory="$temporary_directory/archive"
    lint_log="$temporary_directory/lint.txt"
    records_log="$temporary_directory/records.txt"
    archive_log="$temporary_directory/archive.txt"
    export_log="$temporary_directory/export.txt"
    quartz_log="$temporary_directory/quartz.txt"
    if ! mkdir "$export_directory" "$archive_directory"; then
        log 'cannot create temporary export directories'
        remove_build_temporary
        return 1
    fi

# shellcheck disable=SC2310
    if ! previous_commit="$(last_built_commit)"; then
        log 'cannot read the last-built commit'
        return 1
    fi
# shellcheck disable=SC2310
    if [[ -z "$previous_commit" ]]; then
        if ! printf 'First successful build; no previous V5 baseline.\n' >"$records_log"; then
            log 'cannot write first-build V5 status'
            return 1
        fi
    elif bare_git merge-base --is-ancestor "$previous_commit" "$commit"; then
        records_since="$previous_commit"
    elif records_since="$(bare_git merge-base "$previous_commit" "$commit")"; then
        log "HEAD was force-pushed; checking V5 from merge base $records_since through $commit"
    else
        if ! printf 'V5 could not run: previous commit %s and target commit %s have no merge base.\n' \
            "$previous_commit" "$commit" >"$records_log"; then
            log 'cannot write V5 status'
            return 1
        fi
        records_status=2
    fi
    if [[ -n "$records_since" ]]; then
        kb lint --records-since "$records_since" --until "$commit" --git-dir "$BARE_REPO" \
            >"$records_log" 2>&1 &
        step_pid=$!
        if wait "$step_pid"; then
            records_status=0
        else
            records_status=$?
        fi
        step_pid=""
        if (( stopping != 0 )); then
            return 1
        fi
        if (( records_status == 1 )); then
            log "V5 reported findings for $records_since..$commit"
        elif (( records_status != 0 )); then
            log "V5 could not complete for $records_since..$commit (exit $records_status)"
        fi
    fi

# shellcheck disable=SC2310
    if ! archive_head "$commit" "$archive_directory" "$archive_log"; then
# shellcheck disable=SC2310
        if ! append_report 'V5 source-record check' "$records_log"; then
            log 'cannot append V5 results after archive failure'
        fi
        publish_failed_status 'Export failed' "$archive_log" "$commit"
        remove_build_temporary
        return 1
    fi

    if [[ ! -d "$archive_directory" ]]; then
        if ! printf 'builder: archive output is not a directory\n' >"$archive_log"; then
            log 'cannot write the archive output error'
        fi
        publish_failed_status 'Export failed' "$archive_log" "$commit"
        remove_build_temporary
        return 1
    fi

    KB_CONTENT="$archive_directory" kb lint --strict >"$lint_log" 2>&1 &
    step_pid=$!
    if wait "$step_pid"; then
        lint_status=0
    else
        lint_status=$?
    fi
    step_pid=""
    if (( stopping != 0 )); then
        return 1
    fi
    append_status=0
# shellcheck disable=SC2310
    if ! append_report 'kb lint --strict (non-blocking during migration)' "$lint_log"; then
        append_status=1
    fi
# shellcheck disable=SC2310
    if ! append_report 'V5 source-record check (non-blocking)' "$records_log"; then
        append_status=1
    fi
    if (( append_status != 0 )); then
        publish_failed_status 'Export failed' "$lint_log" "$commit"
        remove_build_temporary
        return 1
    fi
    if (( lint_status != 0 )); then
        log "kb lint --strict reported findings (exit $lint_status); publishing continues"
    fi

    KB_CONTENT="$archive_directory" "$KB_EXPORT_CLI" export \
        "$export_directory" --git-dir "$BARE_REPO" --commit "$commit" \
        >"$export_log" 2>&1 &
    step_pid=$!
    if wait "$step_pid"; then
        :
    else
        export_status=$?
        step_pid=""
        if (( stopping != 0 )); then
            return 1
        fi
        publish_failed_status "Export failed (exit $export_status)" "$export_log" "$commit"
        remove_build_temporary
        return 1
    fi
    step_pid=""
    if (( stopping != 0 )); then
        return 1
    fi
    if ! printf '\n[Build status](/status.html)\n' >>"$export_directory/index.md"; then
        if ! printf 'builder: cannot add status link to exported index\n' >"$export_log"; then
            log 'cannot write the index-link error'
        fi
        publish_failed_status 'Export failed' "$export_log" "$commit"
        remove_build_temporary
        return 1
    fi

    local build_time
    if ! build_time="$(date -u '+%Y%m%dT%H%M%S')"; then
        log 'cannot read the build time'
        return 1
    fi
    build_id="${commit}-${build_time}-$$-$RANDOM"
    staging_directory="$OUTPUT_DIR/.stage-$build_id"
    final_directory="$OUTPUT_DIR/builds/$build_id"
    if ! mkdir "$staging_directory"; then
        if ! printf 'builder: cannot create Quartz staging directory\n' >"$quartz_log"; then
            log 'cannot write the Quartz staging error'
        fi
        publish_failed_status 'Quartz build failed' "$quartz_log" "$commit"
        remove_staging_directory
        remove_build_temporary
        return 1
    fi
    "$QUARTZ_CLI" build --directory "$export_directory" --output "$staging_directory" \
        >"$quartz_log" 2>&1 &
    step_pid=$!
    if wait "$step_pid"; then
        :
    else
        quartz_status=$?
        step_pid=""
        if (( stopping != 0 )); then
            return 1
        fi
        publish_failed_status "Quartz build failed (exit $quartz_status)" "$quartz_log" "$commit"
        remove_staging_directory
        remove_build_temporary
        return 1
    fi
    step_pid=""
    if (( stopping != 0 )); then
        return 1
    fi

    if [[ ! -d "$staging_directory" ]]; then
        if ! printf 'builder: Quartz did not create a build directory\n' >"$quartz_log"; then
            log 'cannot write the Quartz output error'
        fi
        publish_failed_status 'Quartz build failed' "$quartz_log" "$commit"
        remove_staging_directory
        remove_build_temporary
        return 1
    fi

    if [[ -L "$OUTPUT_DIR/current" ]]; then
        if ! previous_target="$(readlink "$OUTPUT_DIR/current")"; then
            if ! printf 'builder: cannot read the current site link\n' >"$quartz_log"; then
                log 'cannot write the current-link error'
            fi
            publish_failed_status 'Site swap failed' "$quartz_log" "$commit"
            remove_staging_directory
            remove_build_temporary
            return 1
        fi
    fi
    if ! mv -T -- "$staging_directory" "$final_directory"; then
        if ! printf 'builder: cannot move Quartz output into the build directory\n' >"$quartz_log"; then
            log 'cannot write the Quartz install error'
        fi
        publish_failed_status 'Quartz output install failed' "$quartz_log" "$commit"
        remove_staging_directory
        remove_build_temporary
        return 1
    fi
    staging_directory=""
    temporary_link="$OUTPUT_DIR/.current.$$"
    if ! ln -s "builds/$build_id" "$temporary_link" || \
        ! mv -Tf -- "$temporary_link" "$OUTPUT_DIR/current"; then
        if ! printf 'builder: cannot atomically replace the current site link\n' >"$quartz_log"; then
            log 'cannot write the site-swap error'
        fi
        publish_failed_status 'Site swap failed' "$quartz_log" "$commit"
        if ! rm -rf -- "$final_directory"; then
            log "cannot remove unpublished build directory $final_directory"
        fi
        if rm -f -- "$temporary_link"; then
            temporary_link=""
        else
            log "cannot remove temporary current link $temporary_link"
        fi
        remove_build_temporary
        return 1
    fi
    temporary_link=""

    state_temporary="$OUTPUT_DIR/.state/.last-built-commit.$$"
    if ! printf '%s\n' "$commit" >"$state_temporary" || \
        ! mv -fT -- "$state_temporary" "$OUTPUT_DIR/.state/last-built-commit"; then
        if ! printf 'builder: cannot persist the last built commit\n' >"$quartz_log"; then
            log 'cannot write the build-state error'
        fi
# shellcheck disable=SC2310
        if restore_current_link "$previous_target"; then
            if ! rm -rf -- "$final_directory"; then
                log "cannot remove unpublished build directory $final_directory"
            fi
        else
            log 'could not restore the previous current link after a state update failure'
        fi
        publish_failed_status 'Build state update failed' "$quartz_log" "$commit"
        remove_build_temporary
        if rm -f -- "$state_temporary"; then
            state_temporary=""
        else
            log "cannot remove temporary state file $state_temporary"
        fi
        return 1
    fi
    state_temporary=""
    if ! rm -f -- "$OUTPUT_DIR/.state/failed-commit"; then
        log 'cannot clear the prior failed-commit marker'
    fi
# shellcheck disable=SC2310
    if ! write_status "Published commit $commit" "$temporary_directory/status.txt" "$commit"; then
        log 'site published but status page was not updated'
    fi

    local build_directory
    for build_directory in "$OUTPUT_DIR"/builds/*; do
        [[ -d "$build_directory" ]] || continue
        if [[ "builds/$(basename "$build_directory")" != "builds/$build_id" \
            && "builds/$(basename "$build_directory")" != "$previous_target" ]]; then
            if ! rm -rf -- "$build_directory"; then
                log "cannot remove old build directory $build_directory"
            fi
        fi
    done

    log "published $commit"
    remove_build_temporary
}

failed_at_start="$(last_failed_commit)"
if [[ -n "$failed_at_start" ]]; then
    if ! rm -f -- "$OUTPUT_DIR/.state/failed-commit"; then
        printf 'builder: cannot clear failed-commit marker for restart retry\n' >&2
        exit 1
    fi
    log "restarting; retrying previously failed commit $failed_at_start once"
fi

while (( stopping == 0 )); do
# shellcheck disable=SC2310
    if head_commit="$(current_head)"; then
        if [[ -z "$head_commit" ]]; then
            log 'bare repository has an unborn HEAD; waiting'
        else
            built_commit="$(last_built_commit)"
            failed_commit="$(last_failed_commit)"
# shellcheck disable=SC2310
            if [[ "$head_commit" == "$failed_commit" ]]; then
                log "skipping failed commit $head_commit until HEAD changes; restart to retry once"
            elif [[ "$head_commit" == "$built_commit" && -L "$OUTPUT_DIR/current" \
                && -d "$OUTPUT_DIR/current" ]]; then
                log "HEAD unchanged at $head_commit"
            else
                if [[ -z "$built_commit" ]]; then
                    log "no previous build; building $head_commit"
                else
                    log "HEAD changed from $built_commit to $head_commit"
                fi
                # SC2310: build_commit checks each fallible step because an if context disables errexit.
# shellcheck disable=SC2310
                if build_commit "$head_commit"; then
                    :
                else
                    build_status=$?
                    if (( stopping == 0 )); then
# shellcheck disable=SC2310
                        if ! record_failed_commit "$head_commit"; then
                            log "failed commit $head_commit may be retried on the next poll"
                        fi
                        log "recorded failed commit $head_commit; skipping until HEAD changes"
                    fi
                    if (( build_status == 0 )); then
                        log 'builder returned a failure status without an error code'
                    fi
                fi
            fi
        fi
    else
        log 'bare repository has an unborn or unreadable HEAD; waiting'
    fi

    if [[ "$BUILD_ONCE" == 1 ]]; then
        break
    fi
    sleep "${POLL_MINUTES}m" &
    sleep_pid=$!
    if wait "$sleep_pid"; then
        :
    else
        sleep_status=$?
        if (( stopping == 0 && sleep_status != 0 )); then
            log "poll sleep exited with status $sleep_status"
        fi
    fi
    sleep_pid=""
done
