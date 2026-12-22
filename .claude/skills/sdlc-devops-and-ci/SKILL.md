---
name: sdlc-devops-and-ci
description: Enforce hardened non-root containers, isolated devcontainer sandboxes, 9-stage least-privilege CI/CD pipelines, and human-gated SemVer releases.
---

# SDLC DevOps, Containers & CI/CD

Apply when authoring or modifying Dockerfiles, `.devcontainer/devcontainer.json`, CI workflows, or release configs.

## 1. Containers & Devcontainer Sandboxes
- **Multi-Stage & Pinned:** Always use multi-stage `AS` builds with `@sha256:` 64-hex digest-pinned base images, non-root `USER`, exec-form `HEALTHCHECK CMD [...]` without `curl`/`wget`, OCI labels, and matching `.dockerignore`.
- **Sandbox Isolation:** Devcontainers must use strict JSON, non-root `remoteUser`, and never mount `$HOME`, `~/.ssh`, `~/.aws`, `~/.config/gh`, or `/var/run/docker.sock`, nor pass `--privileged` or `--network=host`.

## 2. CI/CD Supply Chain & Releases
- **9-Stage Promotion:** `lint -> test -> scan -> build -> sbom -> sign -> deploy-preview -> e2e -> promote` (build once, promote immutable digest).
- **Least Privilege:** Pin GitHub Actions to 40-hex commit SHAs, default `permissions: contents: read`, forbid `pull_request_target`, and enforce manual protected-environment gates on `promote`.
- **Human-Owned Deploys:** Automate SemVer/CHANGELOG PRs via `release-please`; never auto-push or auto-deploy production without explicit human approval.
