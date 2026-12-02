#!/usr/bin/env bash
set -euo pipefail

SITE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT_DIR="$(cd -- "$SITE_DIR/../.." && pwd -P)"
cd "$ROOT_DIR"
TEMP_DIR="$(mktemp -d)"
SITE_DIST_EXISTED=0
if [[ -d "$SITE_DIR/dist" ]]; then
    SITE_DIST_EXISTED=1
fi
PROJECT_NAME="kbsite-test-${RANDOM}-${RANDOM}-$$"
MISSING_AUTH_PROJECT="${PROJECT_NAME}-missing-auth"
EMPTY_CONTAINER="${PROJECT_NAME}-empty"
SITE_PORT="$(uv run --locked python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
BUILDER_UID="$(id -u)"
BUILDER_GID="$(id -g)"
if [[ "$BUILDER_UID" == 0 ]]; then
    BUILDER_UID=1100
    BUILDER_GID=1100
fi
POLL_MINUTES=0.05
unset BIND_ADDRESS
SITE_BASE_URL=kb.example.invalid
BARE_REPO_PATH="$TEMP_DIR/content.git"
HTPASSWD_FILE="$TEMP_DIR/htpasswd"
URL="http://127.0.0.1:$SITE_PORT"

export SITE_PORT BUILDER_UID BUILDER_GID POLL_MINUTES SITE_BASE_URL
export BARE_REPO_PATH HTPASSWD_FILE

cleanup() {
    docker stop -t 2 "$EMPTY_CONTAINER" >/dev/null 2>&1 || true
    docker rm -f "$EMPTY_CONTAINER" >/dev/null 2>&1 || true
    docker compose --project-name "$PROJECT_NAME" --file "$SITE_DIR/compose.yaml" \
        down --volumes --remove-orphans >/dev/null 2>&1 || true
    docker compose --project-name "$MISSING_AUTH_PROJECT" --file "$SITE_DIR/compose.yaml" \
        down --volumes --remove-orphans >/dev/null 2>&1 || true
    if [[ -d "$SITE_DIR/dist" ]]; then
        rm -f -- "$SITE_DIR"/dist/*.whl
        if [[ -d "$TEMP_DIR/site-dist" ]]; then
            local wheel
            for wheel in "$TEMP_DIR"/site-dist/*.whl; do
                [[ -e "$wheel" ]] || continue
                cp -p -- "$wheel" "$SITE_DIR/dist/"
            done
        fi
        if [[ "$SITE_DIST_EXISTED" == 0 ]]; then
            rmdir "$SITE_DIR/dist" 2>/dev/null || true
        fi
    fi
    rm -rf -- "$TEMP_DIR"
}

fail() {
    printf 'site test: %s\n' "$*" >&2
    exit 1
}

compose() {
    docker compose --project-name "$PROJECT_NAME" --file "$SITE_DIR/compose.yaml" "$@"
}

git_fixture() {
    local directory="$1"
    local bare="$2"
    local title="$3"
    local include_conflict="$4"

    mkdir -p "$directory/knowledge/assets" "$directory/sources"
    git -C "$directory" init --quiet --initial-branch=main
    git -C "$directory" config user.name 'Site Fixture'
    git -C "$directory" config user.email 'site-fixture@example.invalid'
    cat >"$directory/knowledge/known.md" <<EOF
---
title: $title
updated: 2026-12-02
ttl: 30
---
# $title

## Claim

Current claim.

[Fixture asset](assets/fixture.txt)
EOF
    printf 'Fixture asset body.\n' >"$directory/knowledge/assets/fixture.txt"
    cat >"$directory/sources/fixture.md" <<'EOF'
---
title: Fixture source
date: 2026-12-01
origin: Fixture source material
synced: 2026-12-02
---

Source record body.
EOF
    mkdir -p "$directory/observations/archived"
    printf 'Observation that must not be published.\n' \
        >"$directory/observations/archived/20261202T000000-abcdef12.md"
    if [[ "$include_conflict" == 1 ]]; then
        mkdir -p "$directory/questions/open"
        cat >"$directory/questions/open/20261202T000000-1234abcd.md" <<'EOF'
---
title: Known page dispute
context: knowledge
kind: conflict
target: knowledge/known.md#claim
claims:
  - {"text": "Conflicting claim.", "source": "sources/fixture.md"}
  - {"text": "A second conflicting claim.", "source": "sources/fixture.md"}
---

The claims disagree.
EOF
    fi
    git -C "$directory" add --all
    git -C "$directory" commit --quiet -m 'Create site fixture'
    git clone --quiet --bare "$directory" "$bare"
    git -C "$directory" remote add origin "$bare"
}

wait_for_page() {
    local path="$1"
    local title="$2"
    local attempt
    for (( attempt = 1; attempt <= 90; attempt += 1 )); do
        if curl --silent --show-error --user 'site:test-password' "$URL$path" \
            --output "$TEMP_DIR/page.html" \
            && grep -Fq "$title" "$TEMP_DIR/page.html"; then
            return 0
        fi
        sleep 1
    done
    compose logs --no-color builder web >&2 || true
    fail "timed out waiting for $path to contain $title"
}

http_code() {
    curl --silent --show-error --output "$TEMP_DIR/response" --write-out '%{http_code}' "$@"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

MYPY_CACHE_DIR=/tmp/kb-mypy-cache-16 just build
mkdir -p "$TEMP_DIR/site-dist"
if [[ -d "$SITE_DIR/dist" ]]; then
    for wheel in "$SITE_DIR"/dist/*.whl; do
        [[ -e "$wheel" ]] || continue
        cp -p -- "$wheel" "$TEMP_DIR/site-dist/"
    done
fi
mkdir -p "$SITE_DIR/dist"
find "$SITE_DIR/dist" -maxdepth 1 -type f -name '*.whl' -delete
shopt -s nullglob
wheels=("$ROOT_DIR"/dist/*.whl)
if (( ${#wheels[@]} != 1 )); then
    fail "just build produced ${#wheels[@]} wheels; expected one"
fi
cp "${wheels[0]}" "$SITE_DIR/dist/"

mkdir -p "$TEMP_DIR/fixture"
git_fixture "$TEMP_DIR/fixture" "$BARE_REPO_PATH" 'Known Wiki Page' 1
printf 'site:%s\n' "$(openssl passwd -apr1 -salt "$(openssl rand -hex 4)" test-password)" \
    >"$HTPASSWD_FILE"
# nginx worker processes run as UID 101 inside the web container.
chmod 0644 "$HTPASSWD_FILE"

compose build
BUILT_WHEEL="$SITE_DIR/dist/$(basename "${wheels[0]}")"
WHEEL_BACKUP="$TEMP_DIR/test-wheel.whl"
cp -- "$BUILT_WHEEL" "$WHEEL_BACKUP"
rm -- "$BUILT_WHEEL"
if compose build builder >"$TEMP_DIR/no-wheel-build.log" 2>&1; then
    fail 'builder image accepted an empty contrib/site/dist/'
fi
grep -Fq 'expected exactly one wheel in contrib/site/dist/, found 0' \
    "$TEMP_DIR/no-wheel-build.log" || fail 'empty wheel error was not clear'
cp -- "$WHEEL_BACKUP" "$BUILT_WHEEL"
cp -- "$WHEEL_BACKUP" "$SITE_DIR/dist/extra-fixture.whl"
if compose build builder >"$TEMP_DIR/multiple-wheel-build.log" 2>&1; then
    fail 'builder image accepted multiple wheels in contrib/site/dist/'
fi
grep -Fq 'expected exactly one wheel in contrib/site/dist/, found 2' \
    "$TEMP_DIR/multiple-wheel-build.log" || fail 'multiple-wheel error was not clear'
rm -- "$SITE_DIR/dist/extra-fixture.whl"
compose up --detach
wait_for_page /knowledge/known 'Known Wiki Page'

status="$(http_code "$URL/knowledge/known")"
[[ "$status" == 401 ]] || fail "page without credentials returned $status, expected 401"
status="$(http_code "$URL/knowledge/assets/fixture.txt")"
[[ "$status" == 401 ]] || fail "asset without credentials returned $status, expected 401"
status="$(http_code "$URL/status.html")"
[[ "$status" == 401 ]] || fail "status without credentials returned $status, expected 401"

MISSING_HTPASSWD="$TEMP_DIR/does-not-exist"
if HTPASSWD_FILE="$MISSING_HTPASSWD" docker compose --project-name "$MISSING_AUTH_PROJECT" \
    --file "$SITE_DIR/compose.yaml" run --rm --no-deps web \
    >"$TEMP_DIR/missing-htpasswd.log" 2>&1; then
    fail 'web container started without an htpasswd file'
fi

status="$(http_code --user 'site:test-password' "$URL/knowledge/known")"
[[ "$status" == 200 ]] || fail "authenticated page returned $status, expected 200"
grep -Fq 'Known Wiki Page' "$TEMP_DIR/response" || fail 'known page title is absent'
status="$(http_code --user 'site:test-password' "$URL/knowledge/assets/fixture.txt")"
[[ "$status" == 200 ]] || fail "authenticated asset returned $status, expected 200"
status="$(http_code --user 'site:test-password' "$URL/status.html")"
[[ "$status" == 200 ]] || fail "authenticated status returned $status, expected 200"

web_id="$(compose ps -q web)"
builder_id="$(compose ps -q builder)"
host_bind_ip="$(docker inspect --format '{{(index (index .HostConfig.PortBindings "80/tcp") 0).HostIp}}' "$web_id")"
[[ "$host_bind_ip" == 127.0.0.1 ]] || fail "web port bound to $host_bind_ip instead of localhost"
readonly_root="$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$web_id")"
[[ "$readonly_root" == true ]] || fail 'web root filesystem is writable'
read_only_repo="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/repo/content.git"}}{{.RW}}{{end}}{{end}}' "$builder_id")"
[[ "$read_only_repo" == false ]] || fail 'bare repository mount is writable'
read_only_output="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/srv/site"}}{{.RW}}{{end}}{{end}}' "$web_id")"
[[ "$read_only_output" == false ]] || fail 'web output mount is writable'
builder_user="$(docker inspect --format '{{.Config.User}}' "$builder_id")"
[[ "$builder_user" == "$BUILDER_UID:$BUILDER_GID" ]] \
    || fail "builder runs as $builder_user instead of $BUILDER_UID:$BUILDER_GID"
restart_policy="$(docker inspect --format '{{.HostConfig.RestartPolicy.Name}}' "$web_id")"
[[ "$restart_policy" == unless-stopped ]] || fail "web restart policy is $restart_policy"
builder_restart_policy="$(docker inspect --format '{{.HostConfig.RestartPolicy.Name}}' "$builder_id")"
[[ "$builder_restart_policy" == unless-stopped ]] \
    || fail "builder restart policy is $builder_restart_policy"

curl --silent --show-error --user 'site:test-password' -D "$TEMP_DIR/headers" \
    "$URL/knowledge/known" --output "$TEMP_DIR/page.html"
grep -Fqi 'X-Content-Type-Options: nosniff' "$TEMP_DIR/headers" \
    || fail 'X-Content-Type-Options header is missing'
grep -Fqi 'Referrer-Policy: strict-origin-when-cross-origin' "$TEMP_DIR/headers" \
    || fail 'Referrer-Policy header is missing'
grep -Fqi 'X-Frame-Options: DENY' "$TEMP_DIR/headers" \
    || fail 'frame options header is missing'
grep -Fqi "Content-Security-Policy: frame-ancestors 'none'" "$TEMP_DIR/headers" \
    || fail 'frame-ancestors policy is missing'
if grep -Eqi '^Server: nginx/[0-9]' "$TEMP_DIR/headers"; then
    fail 'nginx exposed its version'
fi
status="$(http_code --user 'site:test-password' "$URL/knowledge/assets/")"
[[ "$status" != 200 ]] || fail 'asset directory returned a listing'

curl --silent --show-error --user 'site:test-password' "$URL/knowledge/known" \
    --output "$TEMP_DIR/known.html"
grep -Fq 'Disputed' "$TEMP_DIR/known.html" || fail 'conflict callout is absent'
curl --silent --show-error --user 'site:test-password' "$URL/disputed" \
    --output "$TEMP_DIR/disputed.html"
grep -Fq 'Conflicting claim.' "$TEMP_DIR/disputed.html" || fail 'Disputed page is absent'
status="$(http_code --user 'site:test-password' \
    "$URL/observations/archived/20261202T000000-abcdef12")"
[[ "$status" == 404 ]] || fail "observations path returned $status, expected 404"
curl --silent --show-error --user 'site:test-password' "$URL/" --output "$TEMP_DIR/index.html"
grep -Fq 'href="./status"' "$TEMP_DIR/index.html" || fail 'index has no status link'
status="$(http_code --user 'site:test-password' "$URL/status")"
[[ "$status" == 200 ]] || fail "status link target returned $status, expected 200"
grep -Fq 'Builder status' "$TEMP_DIR/response" || fail 'status link does not serve the status page'
status="$(http_code "$URL/status")"
[[ "$status" == 401 ]] || fail "status link without credentials returned $status, expected 401"

first_target="$(compose exec -T builder readlink /output/current)"
first_commit="$(compose exec -T builder cat /output/.state/last-built-commit)"
[[ -n "$first_commit" ]] || fail 'first build did not persist its commit'
compose logs --no-color builder | grep -Fq 'no previous build' \
    || fail 'first build did not report the missing previous commit'
sleep 4
second_target="$(compose exec -T builder readlink /output/current)"
[[ "$first_target" == "$second_target" ]] || fail 'unchanged HEAD triggered a rebuild'
compose logs --no-color builder | grep -Fq 'HEAD unchanged' \
    || fail 'builder did not report an unchanged HEAD'

compose restart builder
sleep 2
restarted_commit="$(compose exec -T builder cat /output/.state/last-built-commit)"
[[ "$restarted_commit" == "$first_commit" ]] || fail 'restart lost the V5 baseline'
restarted_target="$(compose exec -T builder readlink /output/current)"
[[ "$restarted_target" == "$first_target" ]] || fail 'restart rebuilt an unchanged HEAD'

if compose run --rm --no-deps builder >"$TEMP_DIR/second-builder.log" 2>&1; then
    fail 'a second builder acquired the output lock'
fi
grep -Fq 'another builder process holds the output lock' "$TEMP_DIR/second-builder.log" \
    || fail 'second builder did not report the output lock'

mkdir -p "$TEMP_DIR/fixture/knowledge"
cat >>"$TEMP_DIR/fixture/sources/fixture.md" <<'EOF'

This body change violates V5 and must not block publication.
EOF
cat >"$TEMP_DIR/fixture/knowledge/updated.md" <<'EOF'
---
title: Updated Fixture Page
updated: 2026-12-02
---
# Updated Fixture Page

Published after the first build.
EOF
git -C "$TEMP_DIR/fixture" add knowledge/updated.md sources/fixture.md
git -C "$TEMP_DIR/fixture" commit --quiet -m 'Add an updated fixture page'
git -C "$TEMP_DIR/fixture" push --quiet origin main
update_started="$(date +%s)"
wait_for_page /knowledge/updated 'Updated Fixture Page'
update_elapsed="$(( $(date +%s) - update_started ))"
(( update_elapsed <= 20 )) \
    || fail "site update took $update_elapsed seconds with a 3-second poll interval"
compose exec -T builder test -d /output/builds/"$(basename "$first_target")" \
    || fail 'builder removed the build before the current one'
curl --silent --show-error --user 'site:test-password' "$URL/status.html" \
    --output "$TEMP_DIR/status.html"
grep -Fq 'V5 source-record check' "$TEMP_DIR/status.html" \
    || fail 'status page omits the V5 check'
grep -Fq 'existing source records allow only adding superseded_by' "$TEMP_DIR/status.html" \
    || fail 'V5 findings were not written to the status page'
grep -Fq 'deprecated: front matter ttl' "$TEMP_DIR/status.html" \
    || fail 'strict lint findings were not written to the status page'

start_time="$(date +%s)"
compose stop --timeout 3 builder
elapsed="$(( $(date +%s) - start_time ))"
(( elapsed <= 5 )) || fail "builder took $elapsed seconds to stop during its polling sleep"

mkdir -p "$TEMP_DIR/no-open"
NO_OPEN_REPO="$TEMP_DIR/no-open.git"
git_fixture "$TEMP_DIR/no-open" "$NO_OPEN_REPO" 'No Open Questions Page' 0
BARE_REPO_PATH="$NO_OPEN_REPO" compose run --rm --no-deps -e BUILD_ONCE=1 builder \
    >"$TEMP_DIR/no-open-build.log" 2>&1 || fail 'builder failed without questions/open'
! grep -Fq 'pathspec' "$TEMP_DIR/no-open-build.log" \
    || fail 'builder passed a missing questions/open path to git archive'
no_open_target="$(compose exec -T web readlink /srv/site/current)"
compose exec -T web test -d "/srv/site/$no_open_target" \
    || fail 'site built without questions/open was not swapped in'
build_count="$(compose exec -T web find /srv/site/builds -mindepth 1 -maxdepth 1 -type d \
    | wc -l)"
[[ "$build_count" -eq 2 ]] || fail "builder retained $build_count builds instead of two"

current_target="$(compose exec -T web readlink /srv/site/current)"
mkdir -p "$TEMP_DIR/fixture/knowledge"
cat >"$TEMP_DIR/fixture/knowledge/failure-trigger.md" <<'EOF'
---
title: Failed Build Trigger
updated: 2026-12-02
---
# Failed Build Trigger
EOF
git -C "$TEMP_DIR/fixture" add knowledge/failure-trigger.md
git -C "$TEMP_DIR/fixture" commit --quiet -m 'Trigger a failed Quartz build'
git -C "$TEMP_DIR/fixture" push --quiet origin main
git -C "$TEMP_DIR/fixture" push --quiet --force "$NO_OPEN_REPO" main:main
BARE_REPO_PATH="$NO_OPEN_REPO" compose run --rm --no-deps \
    -e BUILD_ONCE=1 -e KB_EXPORT_CLI=/bin/false builder \
    >"$TEMP_DIR/export-failure.log" 2>&1 || fail 'builder exited on an export failure'
export_failed_target="$(compose exec -T web readlink /srv/site/current)"
[[ "$export_failed_target" == "$current_target" ]] || fail 'export failure replaced the served site'
curl --silent --show-error --user 'site:test-password' "$URL/status.html" \
    --output "$TEMP_DIR/status.html"
grep -Fq 'Export failed' "$TEMP_DIR/status.html" \
    || fail 'export failure was not written to the status page'

BARE_REPO_PATH="$NO_OPEN_REPO" compose run --rm --no-deps \
    -e BUILD_ONCE=1 -e QUARTZ_CLI=/bin/false builder \
    >"$TEMP_DIR/quartz-failure.log" 2>&1 || fail 'builder exited on a Quartz failure'
failed_target="$(compose exec -T web readlink /srv/site/current)"
[[ "$failed_target" == "$current_target" ]] || fail 'Quartz failure replaced the served site'
curl --silent --show-error --user 'site:test-password' "$URL/status.html" \
    --output "$TEMP_DIR/status.html"
grep -Fq 'Quartz build failed' "$TEMP_DIR/status.html" \
    || fail 'Quartz failure was not written to the status page'
grep -Fq 'no longer in this branch history' "$TEMP_DIR/status.html" \
    || fail 'builder did not report that the previous V5 commit left branch history'

EMPTY_BARE_REPO="$TEMP_DIR/empty.git"
git init --quiet --bare --initial-branch=main "$EMPTY_BARE_REPO"
BARE_REPO_PATH="$EMPTY_BARE_REPO" docker compose --project-name "$PROJECT_NAME" \
    --file "$SITE_DIR/compose.yaml" run --detach --no-deps --name "$EMPTY_CONTAINER" builder \
    >/dev/null
sleep 2
docker logs "$EMPTY_CONTAINER" 2>&1 | grep -Fq 'unborn HEAD' \
    || fail 'empty bare repository did not log its unborn HEAD'
[[ "$(docker inspect --format '{{.State.Running}}' "$EMPTY_CONTAINER")" == true ]] \
    || fail 'builder exited while waiting on an unborn HEAD'
start_time="$(date +%s)"
docker stop --time 3 "$EMPTY_CONTAINER" >/dev/null
elapsed="$(( $(date +%s) - start_time ))"
(( elapsed <= 5 )) || fail "empty-repo builder took $elapsed seconds to stop"

printf 'site test: Docker build, auth, publication, polling, and failure cases passed\n'
