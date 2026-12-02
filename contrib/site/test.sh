#!/usr/bin/env bash
set -euo pipefail

# SC2310 directives mark compose calls whose status is intentionally asserted.

SITE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT_DIR="$(cd -- "$SITE_DIR/../.." && pwd -P)"
cd "$ROOT_DIR"
TEMP_DIR="$(mktemp -d)"
PROJECT_NAME="kbsite-test-${RANDOM}-${RANDOM}-$$"
MISSING_AUTH_PROJECT="${PROJECT_NAME}-missing-auth"
EMPTY_CONTAINER="${PROJECT_NAME}-empty"
SLOW_CONTAINER="${PROJECT_NAME}-slow"
FAILED_CONTAINER="${PROJECT_NAME}-failed"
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
        --env-file "$TEMP_DIR/compose.env" down --rmi local --volumes --remove-orphans \
        >/dev/null 2>&1 || true
    docker compose --project-name "$MISSING_AUTH_PROJECT" --file "$SITE_DIR/compose.yaml" \
        --env-file "$TEMP_DIR/compose.env" down --rmi local --volumes --remove-orphans \
        >/dev/null 2>&1 || true
    docker rm -f "$SLOW_CONTAINER" "$FAILED_CONTAINER" >/dev/null 2>&1 || true
    docker image rm "${PROJECT_NAME}-builder" >/dev/null 2>&1 || true
    # Put back whatever contrib/site/dist held before the test.
    rm -rf -- "$SITE_DIR/dist"
    if [[ -d "$TEMP_DIR/site-dist-backup" ]]; then
        mv -- "$TEMP_DIR/site-dist-backup" "$SITE_DIR/dist"
    fi
    rm -rf -- "$TEMP_DIR"
}

fail() {
    printf 'site test: %s\n' "$*" >&2
    printf 'site test: last builder log lines:\n' >&2
    docker compose --project-name "$PROJECT_NAME" --env-file "$TEMP_DIR/compose.env" \
        --file "$SITE_DIR/compose.yaml" logs --no-color --tail 40 builder >&2 2>/dev/null || true
    exit 1
}

compose() {
    docker compose --project-name "$PROJECT_NAME" --env-file "$TEMP_DIR/compose.env" \
        --file "$SITE_DIR/compose.yaml" "$@"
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
# shellcheck disable=SC2310
    compose logs --no-color builder web >&2 || true
    fail "timed out waiting for $path to contain $title"
}

http_code() {
    curl --silent --show-error --output "$TEMP_DIR/response" --write-out '%{http_code}' "$@"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

just build
touch "$TEMP_DIR/compose.env"
if [[ -d "$SITE_DIR/dist" ]]; then
    mv -- "$SITE_DIR/dist" "$TEMP_DIR/site-dist-backup"
fi
mkdir -p "$SITE_DIR/dist"
shopt -s nullglob
wheels=("$ROOT_DIR"/dist/*.whl)
if (( ${#wheels[@]} != 1 )); then
    fail "just build produced ${#wheels[@]} wheels; expected one"
fi
cp "${wheels[0]}" "$SITE_DIR/dist/"

mkdir -p "$TEMP_DIR/fixture"
git_fixture "$TEMP_DIR/fixture" "$BARE_REPO_PATH" 'Known Wiki Page' 1
password_salt="$(openssl rand -hex 4)"
password_hash="$(openssl passwd -apr1 -salt "$password_salt" test-password)"
printf 'site:%s\n' "$password_hash" >"$HTPASSWD_FILE"
# nginx worker processes run as UID 101 inside the web container.
chmod 0644 "$HTPASSWD_FILE"

for required_variable in SITE_BASE_URL BARE_REPO_PATH HTPASSWD_FILE; do
    if env -u "$required_variable" docker compose --project-name "$PROJECT_NAME" \
        --env-file "$TEMP_DIR/compose.env" --file "$SITE_DIR/compose.yaml" config \
        >"$TEMP_DIR/missing-variable.log" 2>&1; then
        fail "Compose accepted a missing $required_variable"
    fi
    grep -Fq "$required_variable is required" "$TEMP_DIR/missing-variable.log" \
        || fail "Compose did not explain that $required_variable is required"
done

compose build
BUILT_WHEEL="$SITE_DIR/dist/$(basename "${wheels[0]}")"
WHEEL_BACKUP="$TEMP_DIR/test-wheel.whl"
cp -- "$BUILT_WHEEL" "$WHEEL_BACKUP"
rm -- "$BUILT_WHEEL"
# shellcheck disable=SC2310
if compose build builder >"$TEMP_DIR/no-wheel-build.log" 2>&1; then
    fail 'builder image accepted an empty contrib/site/dist/'
fi
grep -Fq 'expected exactly one wheel in contrib/site/dist/, found 0' \
    "$TEMP_DIR/no-wheel-build.log" || fail 'empty wheel error was not clear'
cp -- "$WHEEL_BACKUP" "$BUILT_WHEEL"
cp -- "$WHEEL_BACKUP" "$SITE_DIR/dist/extra-fixture.whl"
# shellcheck disable=SC2310
if compose build builder >"$TEMP_DIR/multiple-wheel-build.log" 2>&1; then
    fail 'builder image accepted multiple wheels in contrib/site/dist/'
fi
grep -Fq 'expected exactly one wheel in contrib/site/dist/, found 2' \
    "$TEMP_DIR/multiple-wheel-build.log" || fail 'multiple-wheel error was not clear'
rm -- "$SITE_DIR/dist/extra-fixture.whl"
if docker build --build-arg "BUILDER_UID=$BUILDER_UID" --build-arg BUILDER_GID=0 \
    --file "$SITE_DIR/Dockerfile" "$ROOT_DIR" >"$TEMP_DIR/gid-zero-build.log" 2>&1; then
    fail 'builder image accepted BUILDER_GID=0'
fi
quartz_commit="$(docker run --rm --entrypoint cat "${PROJECT_NAME}-builder" \
    /opt/quartz/.quartz-commit)"
[[ "$quartz_commit" == 5a740b3ae06569c5d67a911fcd58cb1353db8110 ]] \
    || fail "Quartz image uses unexpected commit $quartz_commit"
docker run --rm --entrypoint /bin/sh "${PROJECT_NAME}-builder" -ec \
    'test ! -e /usr/local/bin/uv && test ! -e /tmp/uv-cache' \
    || fail 'final image contains uv or its cache'
if grep -Fq 'safe.directory' "$SITE_DIR/Dockerfile"; then
    fail 'Dockerfile sets ineffective safe.directory for the explicit Git directory'
fi
if grep -Fq 'chown -R' "$SITE_DIR/Dockerfile"; then
    fail 'Dockerfile adds a recursive ownership layer'
fi
quartz_install_line="$(grep -n 'npm run install-plugins' "$SITE_DIR/Dockerfile" | cut -d: -f1)"
build_script_copy_line="$(grep -n 'COPY --chmod=0755 contrib/site/build.sh' \
    "$SITE_DIR/Dockerfile" | cut -d: -f1)"
(( build_script_copy_line > quartz_install_line )) \
    || fail 'Dockerfile copies build.sh before the Quartz install layer'
compose up --detach
wait_for_page /knowledge/known 'Known Wiki Page'

status="$(http_code "$URL/knowledge/known")"
[[ "$status" == 401 ]] || fail "page without credentials returned $status, expected 401"
status="$(http_code "$URL/knowledge/assets/fixture.txt")"
[[ "$status" == 401 ]] || fail "asset without credentials returned $status, expected 401"
status="$(http_code "$URL/status.html")"
[[ "$status" == 401 ]] || fail "status without credentials returned $status, expected 401"

EMPTY_HTPASSWD="$TEMP_DIR/empty-htpasswd"
DIRECTORY_HTPASSWD="$TEMP_DIR/htpasswd-directory"
: >"$EMPTY_HTPASSWD"
mkdir "$DIRECTORY_HTPASSWD"
for invalid_htpasswd in "$EMPTY_HTPASSWD" "$DIRECTORY_HTPASSWD"; do
# shellcheck disable=SC2310
    if HTPASSWD_FILE="$invalid_htpasswd" compose --project-name "$MISSING_AUTH_PROJECT" \
        run --rm --no-deps web >"$TEMP_DIR/invalid-htpasswd.log" 2>&1; then
        fail "web container started with invalid htpasswd path $invalid_htpasswd"
    fi
    grep -Fq 'web - htpasswd file is missing or empty' "$TEMP_DIR/invalid-htpasswd.log" \
        || fail 'htpasswd guard did not reject an empty file or directory'
done

status="$(http_code --user 'site:test-password' "$URL/knowledge/known")"
[[ "$status" == 200 ]] || fail "authenticated page returned $status, expected 200"
grep -Fq 'Known Wiki Page' "$TEMP_DIR/response" || fail 'known page title is absent'
status="$(http_code --user 'site:test-password' "$URL/knowledge/assets/fixture.txt")"
[[ "$status" == 200 ]] || fail "authenticated asset returned $status, expected 200"
status="$(http_code --user 'site:test-password' "$URL/status.html")"
[[ "$status" == 200 ]] || fail "authenticated status returned $status, expected 200"
status_commit="$(compose exec -T builder cat /output/.state/last-built-commit)"
grep -Fq "Commit: $status_commit" "$TEMP_DIR/response" \
    || fail 'status page does not show the built commit'
grep -Eq 'Build time \(UTC\): [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z' \
    "$TEMP_DIR/response" || fail 'status page does not show its UTC build time'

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
builder_stop_timeout="$(docker inspect --format '{{.Config.StopTimeout}}' "$builder_id")"
[[ "$builder_stop_timeout" == 10 ]] \
    || fail "builder stop grace period is $builder_stop_timeout seconds instead of 10"

curl --silent --show-error --user 'site:test-password' -D "$TEMP_DIR/headers" \
    "$URL/knowledge/known" --output "$TEMP_DIR/page.html"
grep -Fqi 'X-Content-Type-Options: nosniff' "$TEMP_DIR/headers" \
    || fail 'X-Content-Type-Options header is missing'
grep -Fqi 'Referrer-Policy: strict-origin-when-cross-origin' "$TEMP_DIR/headers" \
    || fail 'Referrer-Policy header is missing'
grep -Fqi 'X-Frame-Options: DENY' "$TEMP_DIR/headers" \
    || fail 'frame options header is missing'
grep -Fqi "Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'" \
    "$TEMP_DIR/headers" || fail 'Content Security Policy is incomplete'
if grep -Eqi '^Server: nginx/[0-9]' "$TEMP_DIR/headers"; then
    fail 'nginx exposed its version'
fi
status="$(http_code --user 'site:test-password' "$URL/knowledge/assets/")"
[[ "$status" != 200 ]] || fail 'asset directory returned a listing'
status="$(http_code "$URL/no-such-page")"
[[ "$status" == 401 ]] || fail "missing page without credentials returned $status, expected 401"
status="$(http_code --user 'site:test-password' "$URL/no-such-page")"
[[ "$status" == 404 ]] || fail "missing page returned $status, expected 404"
curl --silent --show-error --user 'site:test-password' "$URL/404.html" \
    --output "$TEMP_DIR/404.html"
cmp -s "$TEMP_DIR/response" "$TEMP_DIR/404.html" || fail 'Quartz 404 page was not served'

curl --silent --show-error --user 'site:test-password' "$URL/knowledge/known" \
    --output "$TEMP_DIR/known.html"
heading_count="$(grep -oi '<h1[ >]' "$TEMP_DIR/known.html" | wc -l | tr -d '[:space:]')"
[[ "$heading_count" == 1 ]] || fail "known content page has $heading_count H1 elements"
# shellcheck disable=SC2310
if compose exec -T builder grep -RiqE 'fonts\.googleapis\.com|fonts\.gstatic\.com|katex' \
    /output/current --include='*.html'; then
    fail 'built HTML references Google Fonts or KaTeX'
fi
# shellcheck disable=SC2310
if compose exec -T builder grep -Riq 'https://disputed' /output/current --include='*.xml'; then
    fail 'empty SITE_BASE_URL produced a disputed sitemap URL'
fi
# shellcheck disable=SC2310
if ! compose exec -T builder grep -Riq 'https://kb.example.invalid' /output/current \
    --include='*.xml'; then
    fail 'SITE_BASE_URL is missing from the generated XML indexes'
fi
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
# shellcheck disable=SC2310
compose logs --no-color builder | grep -F 'no previous build' >/dev/null \
    || fail 'first build did not report the missing previous commit'
sleep 4
second_target="$(compose exec -T builder readlink /output/current)"
[[ "$first_target" == "$second_target" ]] || fail 'unchanged HEAD triggered a rebuild'
# shellcheck disable=SC2310
compose logs --no-color builder | grep -F 'HEAD unchanged' >/dev/null \
    || fail 'builder did not report an unchanged HEAD'

compose restart builder
sleep 2
restarted_commit="$(compose exec -T builder cat /output/.state/last-built-commit)"
[[ "$restarted_commit" == "$first_commit" ]] || fail 'restart lost the V5 baseline'
restarted_target="$(compose exec -T builder readlink /output/current)"
[[ "$restarted_target" == "$first_target" ]] || fail 'restart rebuilt an unchanged HEAD'

# shellcheck disable=SC2310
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
# shellcheck disable=SC2310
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

cat >"$TEMP_DIR/slow-quartz.sh" <<'EOF'
#!/bin/sh
exec node -e 'setTimeout(() => {}, 30000)'
EOF
chmod 0755 "$TEMP_DIR/slow-quartz.sh"
cat >"$TEMP_DIR/fixture/knowledge/stop-during-build.md" <<'EOF'
---
title: Stop During Build
updated: 2026-12-02
---
# Stop During Build
EOF
git -C "$TEMP_DIR/fixture" add knowledge/stop-during-build.md
git -C "$TEMP_DIR/fixture" commit --quiet -m 'Start the slow Quartz fixture build'
git -C "$TEMP_DIR/fixture" push --quiet origin main
compose stop --timeout 3 builder
compose run --detach --no-deps --name "$SLOW_CONTAINER" \
    --volume "$TEMP_DIR/slow-quartz.sh:/tmp/slow-quartz.sh:ro" \
    -e QUARTZ_CLI=/tmp/slow-quartz.sh builder >/dev/null
slow_container_id="$(docker inspect --format '{{.Id}}' "$SLOW_CONTAINER")"
stage_found=0
for (( attempt = 1; attempt <= 90; attempt += 1 )); do
    if docker exec "$slow_container_id" sh -c \
        'test -n "$(find /output -mindepth 1 -maxdepth 1 -type d -name ".stage-*" -print -quit)"'; then
        stage_found=1
        break
    fi
    sleep 1
done
[[ "$stage_found" == 1 ]] || fail 'slow Quartz fixture never created a staging directory'
start_time="$(date +%s)"
docker stop --time 10 "$slow_container_id" >/dev/null
elapsed="$(( $(date +%s) - start_time ))"
(( elapsed <= 5 )) || fail "builder took $elapsed seconds to stop during Quartz"
docker rm "$slow_container_id" >/dev/null
compose up --detach builder
wait_for_page /knowledge/stop-during-build 'Stop During Build'
# shellcheck disable=SC2310
if compose exec -T builder sh -c \
    "test -z \"\$(find /output -mindepth 1 -maxdepth 1 -type d -name '.stage-*' -print -quit)\""; then
    :
else
    fail 'a stale .stage-* directory remained after the next start'
fi
# shellcheck disable=SC2310
if compose exec -T builder sh -c \
    "test -z \"\$(find /tmp -mindepth 1 -maxdepth 1 -type d -name 'kb-site-build.*' -print -quit)\""; then
    :
else
    fail 'a stale build temporary directory remained after the next start'
fi
# shellcheck disable=SC2310
if compose exec -T builder sh -c \
    "test -z \"\$(find /tmp -mindepth 1 -maxdepth 1 -type d -name 'tmp.*' -print -quit)\""; then
    :
else
    fail 'a stale /tmp/tmp.* directory remained after the next start'
fi

git -C "$TEMP_DIR/fixture" reset --hard --quiet "$first_commit"
cat >>"$TEMP_DIR/fixture/sources/fixture.md" <<'EOF'

This force-pushed body change violates V5.
EOF
cat >"$TEMP_DIR/fixture/knowledge/force-push.md" <<'EOF'
---
title: Force Push Fixture
updated: 2026-12-02
---
# Force Push Fixture
EOF
git -C "$TEMP_DIR/fixture" add --all
git -C "$TEMP_DIR/fixture" commit --quiet -m 'Force-push a V5 record change'
git -C "$TEMP_DIR/fixture" push --quiet --force origin main
wait_for_page /knowledge/force-push 'Force Push Fixture'
# shellcheck disable=SC2310
compose logs --no-color builder | grep -F 'checking V5 from merge base' >/dev/null \
    || fail 'force push did not run V5 from its merge base'
curl --silent --show-error --user 'site:test-password' "$URL/status.html" \
    --output "$TEMP_DIR/status.html"
grep -Fq 'V5: existing source records allow only adding superseded_by' \
    "$TEMP_DIR/status.html" || fail 'force-push V5 finding was not checked'

rm -rf -- "$TEMP_DIR/fixture/questions/open"
git -C "$TEMP_DIR/fixture" add --all
git -C "$TEMP_DIR/fixture" commit --quiet -m 'Remove open questions for the fixture'
git -C "$TEMP_DIR/fixture" push --quiet origin main
sleep 4
# shellcheck disable=SC2310
! compose logs --no-color builder | tail -n 50 | grep -F 'pathspec' >/dev/null \
    || fail 'builder passed missing questions/open to git archive'
build_count="$(compose exec -T web find /srv/site/builds -mindepth 1 -maxdepth 1 -type d \
    | wc -l)"
[[ "$build_count" -eq 2 ]] || fail "builder retained $build_count builds instead of two"

current_target="$(compose exec -T web readlink /srv/site/current)"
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
failure_commit="$(git -C "$TEMP_DIR/fixture" rev-parse HEAD)"
compose stop --timeout 3 builder
# shellcheck disable=SC2310
compose run --rm --no-deps \
    -e BUILD_ONCE=1 -e KB_EXPORT_CLI=/bin/false builder \
    >"$TEMP_DIR/export-failure.log" 2>&1 || fail 'builder exited on an export failure'
export_failed_target="$(compose exec -T web readlink /srv/site/current)"
[[ "$export_failed_target" == "$current_target" ]] || fail 'export failure replaced the served site'
curl --silent --show-error --user 'site:test-password' "$URL/status.html" \
    --output "$TEMP_DIR/status.html"
if ! grep -Fq 'Export failed' "$TEMP_DIR/status.html"; then
    cat "$TEMP_DIR/export-failure.log" "$TEMP_DIR/status.html" >&2
    fail 'export failure was not written to the status page'
fi

FAKE_PYTHON_DIR="$TEMP_DIR/fake-python"
mkdir "$FAKE_PYTHON_DIR"
cat >"$FAKE_PYTHON_DIR/python3" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod 0755 "$FAKE_PYTHON_DIR/python3"
compose exec -T web cat /srv/site/status.html >"$TEMP_DIR/status-before-empty-write.html"
compose run --rm --no-deps \
    --volume "$FAKE_PYTHON_DIR:/tmp/fake-python:ro" \
    -e BUILD_ONCE=1 -e KB_EXPORT_CLI=/bin/false \
    -e PATH=/tmp/fake-python:/tmp/kb-project/.venv/bin:/usr/local/bin:/usr/bin:/bin builder \
    >"$TEMP_DIR/empty-status-write.log" 2>&1
compose exec -T web cat /srv/site/status.html >"$TEMP_DIR/status-after-empty-write.html"
cmp -s "$TEMP_DIR/status-before-empty-write.html" "$TEMP_DIR/status-after-empty-write.html" \
    || fail 'an empty status write replaced the existing status page'
grep -Fq 'status page is empty or unreadable' "$TEMP_DIR/empty-status-write.log" \
    || fail 'empty status write was not rejected'

failed_commit="$(compose exec -T web cat /srv/site/.state/failed-commit)"
[[ "$failed_commit" == "$failure_commit" ]] \
    || fail 'failed commit SHA was not persisted'

compose run --detach --no-deps --name "$FAILED_CONTAINER" \
    -e QUARTZ_CLI=/bin/false builder >/dev/null
skip_logged=0
for (( attempt = 1; attempt <= 60; attempt += 1 )); do
    if docker logs "$FAILED_CONTAINER" 2>&1 \
        | grep -F "skipping failed commit $failure_commit until HEAD changes" >/dev/null; then
        skip_logged=1
        break
    fi
    sleep 1
done
[[ "$skip_logged" == 1 ]] || fail 'failed commit was not skipped on the next poll'
restart_logged=0
if docker logs "$FAILED_CONTAINER" 2>&1 \
    | grep -F "restarting; retrying previously failed commit $failure_commit once" >/dev/null; then
    restart_logged=1
fi
[[ "$restart_logged" == 1 ]] || fail 'restart did not retry the failed commit once'
failed_target="$(compose exec -T web readlink /srv/site/current)"
[[ "$failed_target" == "$current_target" ]] || fail 'failed build replaced the served site'
curl --silent --show-error --user 'site:test-password' "$URL/status.html" \
    --output "$TEMP_DIR/status.html"
grep -Fq "skipping commit $failure_commit until HEAD changes" "$TEMP_DIR/status.html" \
    || fail 'status page does not explain the failed-commit skip'
start_time="$(date +%s)"
docker stop --time 10 "$FAILED_CONTAINER" >/dev/null
elapsed="$(( $(date +%s) - start_time ))"
(( elapsed <= 5 )) || fail "failed builder took $elapsed seconds to stop"
docker rm "$FAILED_CONTAINER" >/dev/null
compose up --detach builder
wait_for_page /knowledge/failure-trigger 'Failed Build Trigger'
# shellcheck disable=SC2310
compose logs --no-color builder | grep -F 'retrying previously failed commit' >/dev/null \
    || fail 'builder restart did not report its retry'
# shellcheck disable=SC2310
if compose exec -T builder test -e /output/.state/failed-commit; then
    fail 'successful restart did not clear the failed-commit marker'
fi

EMPTY_BARE_REPO="$TEMP_DIR/empty.git"
git init --quiet --bare --initial-branch=main "$EMPTY_BARE_REPO"
# The empty-repository builder needs the output lock the service builder holds.
compose stop --timeout 3 builder
BARE_REPO_PATH="$EMPTY_BARE_REPO" docker compose --project-name "$PROJECT_NAME" \
    --env-file "$TEMP_DIR/compose.env" --file "$SITE_DIR/compose.yaml" \
    run --detach --no-deps --name "$EMPTY_CONTAINER" builder \
    >/dev/null
unborn_logged=0
for (( attempt = 1; attempt <= 30; attempt += 1 )); do
    if docker logs "$EMPTY_CONTAINER" 2>&1 \
        | grep -F 'bare repository has an unborn HEAD; waiting' >/dev/null; then
        unborn_logged=1
        break
    fi
    sleep 1
done
[[ "$unborn_logged" == 1 ]] || fail 'empty bare repository did not log its unborn HEAD'
empty_container_running="$(docker inspect --format '{{.State.Running}}' "$EMPTY_CONTAINER")"
[[ "$empty_container_running" == true ]] \
    || fail 'builder exited while waiting on an unborn HEAD'
start_time="$(date +%s)"
docker stop --time 3 "$EMPTY_CONTAINER" >/dev/null
elapsed="$(( $(date +%s) - start_time ))"
(( elapsed <= 5 )) || fail "empty-repo builder took $elapsed seconds to stop"

printf 'site test: Docker build, auth, publication, polling, and failure cases passed\n'
