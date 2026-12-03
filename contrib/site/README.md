# LAN knowledge base site

This Compose project builds a static Quartz site from a read-only bare content repository. The builder polls for commits and publishes completed builds to a named volume. nginx serves the current build on localhost behind basic authentication.

## First install on DSM 7.2

DSM does not include `just` or `uv`. Build the Python wheel on a workstation with this repository and copy the single wheel to the NAS project directory.

```sh
just build
mkdir -p contrib/site/dist
cp dist/*.whl contrib/site/dist/
```

Copy the repository's root `pyproject.toml`, `uv.lock`, `README.md`, and `LICENSE.md`, plus `contrib/site/`, to the NAS while preserving those paths. Include the wheel in `contrib/site/dist/`. The Docker image build needs internet access to Docker Hub, GitHub, npm, and GitHub Container Registry (GHCR). It downloads the pinned Quartz source and plugins, Node and nginx base images, and uv. Use Docker Engine 24 or newer for the Dockerfile heredoc.

Create an htpasswd file in the NAS project directory. `openssl passwd -apr1` prompts for the password. nginx workers run as UID 101 in the web container, so that UID must be able to read the hash file.

```sh
printf 'alex:%s\n' "$(openssl passwd -apr1)" > htpasswd
chmod 0644 htpasswd
```

Create the Compose environment file and edit every deployment value:

```sh
cp .env.example .env
```

`BARE_REPO_PATH` must name the NAS bare content repository. Set `BUILDER_UID` and `BUILDER_GID` to an account that can read it; GID 0 is refused. `HTPASSWD_FILE` must name the readable htpasswd file. `SITE_BASE_URL` is required and must be a hostname without a scheme, such as `kb.example.internal`. Leave `BIND_ADDRESS` at `127.0.0.1` so clients reach the site through DSM's reverse proxy.

The project directory must contain `compose.yaml`, `nginx.conf`, `.env`, and the Dockerfile inputs. Start the project from that directory:

```sh
sudo docker compose build
sudo docker compose up --detach
```

`sudo` may discard exported shell variables, so Compose reads values from `.env`. DSM Container Manager also reads the project's `.env` file. No user-specific filesystem path is set as a Compose default.

## DSM reverse proxy, access profile, and certificate

1. In **Control Panel → Login Portal → Advanced → Access Control Profile**, create a profile. Add allow rules for the LAN and WireGuard CIDRs, then a deny rule for all other sources. DSM applies rules from top to bottom.
2. In **Control Panel → Login Portal → Advanced → Reverse Proxy**, create an HTTPS source for the internal site hostname and forward it to `http://127.0.0.1:38417` (or the configured `SITE_PORT`). Select the access control profile on this rule.
3. In **Control Panel → Security → Certificate**, import or create the certificate for the internal hostname. Click **Configure** and assign that certificate to the reverse proxy's hostname service.
4. Add an AdGuard Home DNS rewrite for `SITE_BASE_URL` to the NAS address. Do not add a public DNS record or router port forward.

The site port binds to localhost. nginx requires basic authentication for pages, assets, `/404.html`, and `/status.html`. nginx serves Quartz's `404.html` for missing pages. The Content Security Policy permits Quartz's inline scripts and styles, `new Function`, and scripts from jsDelivr.

Quartz 5.3.1 locks the graph plugin to 1.0.10. That plugin hard-codes jsDelivr URLs for D3 and PixiJS and exposes no option to use local copies. Removing jsDelivr from the policy while keeping the graph requires a change to the plugin. The Obsidian-flavored Markdown plugin renders Mermaid blocks with its bundled Pele assets and uses jsDelivr as a fallback.

## Build behavior

Quartz is pinned to tag `v5.3.1` and verified against its full commit ID. The builder archives only `knowledge/`, `sources/`, and `questions/open/` from the selected commit. It runs `kb lint --strict`, checks V5 source-record changes commit by commit, exports with `kb export --commit SHA`, then builds Quartz. Lint and V5 findings appear on the status page and do not block publication. A failed export or Quartz build leaves the last successful site live.

The status page shows its UTC build time and the commit being built. After a failed commit, the builder records that SHA in `.state/`, reports that it is skipping it until `HEAD` changes, and does not retry it on each poll. Restarting the builder clears that marker and retries the current commit once. After a force push, V5 checks from the merge base to the target commit. The output volume retains the current and previous successful builds.

To force a rebuild of the current commit, remove the last-built marker and restart the builder:

```sh
sudo docker compose exec builder rm -f /output/.state/last-built-commit
sudo docker compose restart builder
```

The Quartz configuration disables the network-dependent og-image and LaTeX plugins, uses local fonts, and disables the duplicate article-title component. Site HTML therefore does not request Google Fonts or KaTeX.

## Test

`test.sh` builds the wheel and images, creates temporary fixture repositories and an htpasswd file, then starts a uniquely named Compose project on a free localhost port. It checks the image's wheel and user guards, Compose's required variables, auth and nginx headers, the CSP and 404 route, local-only assets and one H1 per page, commit-specific export and V5 checks, empty status-write preservation, failure and restart behavior, TERM handling during Quartz, and cleanup of staging directories. It removes the test image and build output on exit.

Run it from any directory:

```sh
contrib/site/test.sh
```

Check that the fixture export publishes successfully, the authenticated page response includes the expected CSP, and the asset, status, and 404 routes require authentication. The script checks headers and output files. To verify browser rendering, open the local and global graphs and a page with a Mermaid block. Confirm that the graph loads D3 and PixiJS from jsDelivr, the diagram loads Pele from the site, and the browser reports no CSP violations.

The repository's `just lint` recipe does not run shellcheck. `build.sh` and `test.sh` are checked with `bash -n`, `shellcheck`, and `shellcheck -o all`.
