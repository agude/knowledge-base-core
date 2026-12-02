# LAN knowledge base site

This directory builds a static Quartz site from a read-only bare content repository. The builder polls the repository and publishes a completed build to a named volume. nginx serves that volume on localhost with basic authentication.

## Versions

- Quartz: `v5.3.1`, cloned at that tag and installed with its committed `package-lock.json` using `npm ci`.
- Node: `node:22.22.0-bookworm-slim`, matching Quartz 5.3.1's `.node-version`.
- nginx: `nginx:1.31.10-alpine`.
- uv: `ghcr.io/astral-sh/uv:0.12.18`, used to install the wheel's locked runtime dependencies.

Quartz 5.3.1 reads plugin configuration from `quartz.config.yaml` and loads TypeScript overrides from `quartz.ts`. The maintained `quartz.config.ts` is copied to `quartz.ts` in the image; it loads `quartz.layout.ts`. The Obsidian and GFM plugin options are in `quartz.config.yaml`. Their names were checked against the `v5.3.1` source and plugin documentation.

## Build and start

Run these commands from the repository root to build the wheel and place it in the Docker build context:

```sh
just build
mkdir -p contrib/site/dist
cp dist/*.whl contrib/site/dist/
```

Create an htpasswd file. `openssl passwd -apr1` prompts for the password; nginx reads the hash at runtime.

```sh
openssl passwd -apr1
```

Write the result as `username:hash`. nginx worker processes run as UID 101
inside the web container, so that UID must be able to read the file. For
example:

```sh
printf 'alex:%s\n' "$(openssl passwd -apr1)" > contrib/site/htpasswd
sudo chgrp 101 contrib/site/htpasswd
chmod 0640 contrib/site/htpasswd
```

Set the deployment values. Use the numeric UID and GID that own the NAS bare repository so the builder can read it. Keep `BIND_ADDRESS` at `127.0.0.1`; this prevents direct LAN access to the published port.

```sh
export BARE_REPO_PATH=/volume1/homes/agude/git/knowledge-content.git
export BUILDER_UID=1100
export BUILDER_GID=1100
export HTPASSWD_FILE="$PWD/contrib/site/htpasswd"
export BIND_ADDRESS=127.0.0.1
export SITE_PORT=38417
export SITE_BASE_URL=kb.example.internal
export POLL_MINUTES=5
```

Build and start the services from `contrib/site/`:

```sh
cd contrib/site
docker compose build
docker compose up --detach
```

The builder runs as `BUILDER_UID:BUILDER_GID`. It archives only paths present in the current commit from `knowledge/`, `sources/`, and `questions/open/`, then runs `kb export`, `kb lint --strict`, and the V5 source-record check. Lint findings are non-blocking during migration and appear on `/status.html`. The generated index links to the status page. Only export or Quartz build failures prevent the site swap; those failures update `/status.html` while the previous site remains served.

The last successfully published commit lives in the output volume at `.state/last-built-commit`. The current site is a `current` symlink to a build directory. The builder retains the current and previous successful builds. On a restart it skips an unchanged commit. If the previous commit is no longer an ancestor of the bare repository's `HEAD`, it skips V5 and records that in the status page.

The web container uses a read-only root filesystem and writable `tmpfs` mounts for nginx's runtime paths. The htpasswd file is required at startup. Basic authentication applies to pages, assets, and the status page. The only Content Security Policy directive is `frame-ancestors 'none'`; verify the rendered pages in a browser during deployment.

## DSM access

1. In DSM **Login Portal → Advanced → Reverse Proxy**, create an HTTPS proxy for the internal site name and forward it to `http://127.0.0.1:38417` (use the configured `SITE_PORT`).
2. Attach a DSM access control profile to the proxy. Allow `192.168.1.0/24` (LAN) and `192.168.2.0/24` (WireGuard); deny other networks, including `192.168.4.0/24` (Kids VLAN).
3. In AdGuard Home, add a DNS rewrite for `SITE_BASE_URL` to the NAS address. Do not add a public DNS record or router port forward. Leave `SITE_BASE_URL` empty to omit Quartz's absolute canonical URL and CNAME output.
4. Use a DNS-01 certificate or an internal certificate for HTTPS. The reverse proxy is the only network route to the site port by default, and nginx still requires the htpasswd login.

## Test

`test.sh` builds the wheel and images, confirms the image rejects zero or multiple wheels, creates temporary fixture repositories and an htpasswd file, then starts a uniquely named Compose project on a free localhost port. It checks localhost binding, read-only mounts and root filesystem, restart policies, authentication for pages, assets, and status, required htpasswd, response headers, page titles, the conflict callout and Disputed page, observations exclusion, status link, polling and restart state, single-builder locking, commit updates, empty `questions/open`, unborn HEAD handling, prompt shutdown, and keeping the served site after export or Quartz failures. It removes the project and its named volume on exit.

Run it from any directory:

```sh
contrib/site/test.sh
```

The repository's `just lint` recipe does not run shellcheck. `build.sh` and `test.sh` are checked separately with `bash -n` and shellcheck 0.9.0.
