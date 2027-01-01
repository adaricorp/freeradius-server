# freeradius-server (multi-arch)

Multi-architecture (`linux/amd64` + `linux/arm64`) build of the official
[FreeRADIUS](https://www.freeradius.org/) server container image.

**Published image**: `ghcr.io/adaricorp/freeradius-server:<version>`

## Why this repo exists

The official image, `freeradius/freeradius-server`, is published
**`linux/amd64` only** — a single manifest, not a manifest list, verified across
`3.2.x`, `latest-3.2` and `latest`. It can't start on an arm64 host at all.

The FreeRADIUS maintainers *do* build multi-arch — but into two differently
named repositories, neither of which is usable as a pinned production image:

| Docker Hub repo | Arches | Freshness |
|---|---|---|
| `freeradius/freeradius-server` | amd64 only | current |
| `freeradius/freeradius-test` | amd64 + arm64 + armv7 | **stale at 3.2.8** |
| `freeradius/freeradius-dev` | amd64 + arm64 + armv7 + armv6 | rolling branch build |

`freeradius-test` is stale because upstream's `dockerhub-releases.yml` has
failed on every run since 2026-04-01 (the 3.2.8 rebuild, 3.2.9 and 3.2.10, on
*all* arches including amd64). Their matrix generator picks up the **peeled**
annotated-tag ref, so `^{}` leaks into the Docker tag:

```console
BUILD ubuntu22 release_3_2_10^{}
ERROR: failed to build: invalid tag
  "freeradius/freeradius-test:arm64v8-3.2.10^{}-ubuntu22": invalid reference format
```

See FreeRADIUS/freeradius-server#2780 (open since 2019).

## How it works

Nothing is forked. The build checks out upstream at the pinned release tag, adds
the few upstream fixes in `patches/` (see "Patches" below) and builds *their*
unmodified `scripts/docker/dists/ubuntu22/Dockerfile`, then puts one small layer
over it, this repo's `Dockerfile` (see "Test keys" below). The upstream build stays on the runner; only the image with that layer
is pushed. Upstream's Dockerfile is the same dist their own
`freeradius/freeradius-server:<version>` is built from
(`DOCKER_DEFAULT_UBUNTU := ubuntu22`; the published 3.2.10 image carries
`LABEL org.opencontainers.image.version=22.04`).

Staying on upstream's Dockerfile is the point, not an aesthetic choice: this
image is a drop-in replacement for the official one, so it keeps the layout that
Dockerfile produces — `freerad` at **uid/gid 101**, config at `/etc/freeradius`,
and the `/etc/raddb` symlink.
A hand-rolled "thin image that apt-installs freeradius" would break all of it,
because the distro package puts config under `/etc/freeradius/3.0/` instead.

Each architecture is built on a **native runner** (`ubuntu-24.04` /
`ubuntu-24.04-arm`) and the two are merged into a manifest list. FreeRADIUS
compiles from source (`mk-build-deps` + `dpkg-buildpackage`), which is slow and
flaky under emulation. This mirrors upstream's own split-per-arch-then-merge job layout.

| File | Purpose |
|------|---------|
| `.freeradius-version` | The pinned release. Single source of truth: the workflow derives the upstream git tag, the published image tags, and the post-build version assertion from this one value. |
| `.github/workflows/build-and-publish.yml` | Per-arch native build of upstream's Dockerfile → smoke test → manifest merge → push to `ghcr.io/adaricorp/freeradius-server`. |
| `patches/` | Fixes that upstream has committed and no release has yet. |
| `renovate.json` | Bumps `.freeradius-version` when upstream ships a new 3.2.x release. |

### Published tags

For `FREERADIUS_VERSION=3.2.10`: `3.2.10`, `3.2` , `latest`, and `sha-<short>`
— all multi-arch manifest lists — plus the `amd64-3.2.10` / `arm64-3.2.10`
inputs they were merged from.

### Build-time assertions

Every build fails loudly rather than publishing something subtly wrong:

- `freeradius -v` inside the image must report the **pinned version** (tag and
  binaries cannot drift);
- `freerad` must be **uid/gid 101** and `/etc/raddb` must be a symlink
  (upstream's layout);
- the merged manifest list must advertise **both** `linux/amd64` and
  `linux/arm64`.

## Versioning & updates

1. Renovate watches upstream's `freeradius/freeradius-server` Docker Hub tags —
   a tag there means the `release_X_Y_Z` git tag we build from exists — and
   opens a PR bumping `.freeradius-version`.
2. Merging that PR triggers this workflow, which publishes
   `ghcr.io/adaricorp/freeradius-server:<new version>` for both architectures.

Renovate is restricted to the **3.2 stable series**; moving to 4.x is a
deliberate, tested decision, not a bot PR.

The workflow also rebuilds weekly on a schedule. That republishes the *same*
version tag with a freshly patched `ubuntu:22.04` runtime base — upstream does
the same, for the same reason — so a pinned version keeps picking up base-OS
security fixes between FreeRADIUS releases. Immutable `sha-` tags are published
alongside if a specific build ever needs pinning.

If upstream ever publishes multi-arch under `freeradius/freeradius-server`
itself, use that image and archive this repo.

## Licensing & provenance

This repo contains only build glue and the patches in `patches/`, which are
upstream's own commits — no other FreeRADIUS source and no modified Dockerfile.
The published image is built from
[FreeRADIUS](https://github.com/FreeRADIUS/freeradius-server) source at a public
release tag plus those patches, and FreeRADIUS is licensed
**GPL-2.0-or-later**. Every image records exactly what it was built from:

```console
$ docker inspect ghcr.io/adaricorp/freeradius-server:3.2.10 \
    --format '{{json .Config.Labels}}' | jq
{
  "upstream.repository": "https://github.com/FreeRADIUS/freeradius-server",
  "upstream.ref": "release_3_2_10",
  "upstream.patches": "https://github.com/adaricorp/freeradius-server/tree/<commit>/patches",
  "upstream.dist": "ubuntu22",
  "org.opencontainers.image.licenses": "GPL-2.0-or-later",
  ...
}
```

## Patches

`patches/` holds upstream commits that no 3.2 release has yet, in the order they
apply. Each names the commit it was taken from. A patch belongs here only if
the fix can't wait for upstream's next release, and it leaves with the first
release that has it: `git am` then fails and stops the build, so a pull request
that raises `.freeradius-version` also deletes the patches that release contains,
and the line in the smoke test that looks for them.

| Patch | What it is for |
|---|---|
| `0001`, part of upstream `dab04c8462fb` | A helper that the next one uses |
| `0002`, upstream `1e008c5f88c2` | 3.2.11 cuts a name in a client certificate at an embedded NUL, so `admin\0.example.com` reads as `admin`. This refuses such a certificate, and reads names in any encoding |
| `0003`, upstream `7e098ff80c4f` | 3.2.11 decodes escapes in those names, so `adm\151n` reads as `admin` |

## Test keys

Upstream's build runs `raddb/certs`' Makefile, which leaves a test CA **with
its private key**, a signed client certificate and key, and PKCS#12 bundles
under `/etc/freeradius/certs`, valid 60 days from the build. Every copy of
this public image carries the same ones, and the stock `eap` module trusts
that CA, so anyone holding them could pass EAP-TLS.
This repo's `Dockerfile` deletes them, keeping only `ca.pem` and `server.pem`,
which the stock `eap` module needs in order to load. The smoke test fails the
build if a test key comes back.

## Weekly rebuild

The schedule rebuilds the same version every Monday, with no layer cache and a
freshly pulled base, so the image picks up Ubuntu security fixes. GitHub
switches a public repository's scheduled workflows off after 60 days without a
commit, so every run also re-enables the workflow through the API (the
`keepalive` job). If the workflow is ever off all the same, re-enable it under
Actions.
