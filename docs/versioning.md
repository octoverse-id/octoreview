# Versioning policy

Octoreview follows [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html).

## Release line policy

The server shipped `1.0.0-rc.N` tags (`rc.2` to `rc.4`; `rc.1` was never tagged), then `1.0.0`.
The owner cut `1.0.0` on 2026-11-26 on the CI evidence (the storage emulators and each SDK's `s3`
integration run) instead of waiting for a production integration on a real `s3` account, so AWS
S3 is "beta" in `1.0.0` until an operator's run passes (`docs/release.md`, "Operator smoke
runs"). Release candidates publish immutable image tags without moving `latest` or stable
aliases.

## Image tags

`ghcr.io/octoverse-id/octoreview` (`docs/release.md` describes how each is published):

| Tag | Moves | Published by |
| --- | --- | --- |
| `X.Y.Z` | never | a `vX.Y.Z` tag |
| `X.Y.Z-rc.N` | never | a `vX.Y.Z-rc.N` tag; candidates move no other tag |
| `X.Y` | to the newest `X.Y.x` release | a `vX.Y.Z` tag that is the newest in its line |
| `latest` | to the newest release | a `vX.Y.Z` tag that is the newest overall; candidates never move it |
| `edge` | to main's tip | every green CI run on `main` (amd64, unattested, not for production) |
| `sha-<commit>` | never | the same run as `edge`; SDK CI pins one of these |

## Server and SDK compatibility

The Go (`github.com/octoverse-id/octoreview-go`), PHP (`octoverse-id/octoreview-php`) and JavaScript
(`@octoverse-id/octoreview`) SDKs share one version line. Each SDK's `docs/versioning.md` records
the server images its integration suite ran against.

| SDK | Server | Notes |
| --- | --- | --- |
| `0.1.0` | `1.0.0` and later | its integration suites passed against `1.0.0-rc.3` through `1.2.0` ([go](https://github.com/octoverse-id/octoreview-go/blob/main/docs/versioning.md), [php](https://github.com/octoverse-id/octoreview-php/blob/main/docs/versioning.md), [js](https://github.com/octoverse-id/octoreview-js/blob/main/docs/versioning.md)) |
| `0.2.0` | `1.3.0` and later for the namespace rating aggregate | Go `Ratings.Aggregate`, PHP `ratings()->aggregate`, JavaScript `ratings.aggregate`; the other methods keep working with `1.0.0` and later. Its integration suites ran against `1.3.0` |

SDK `0.2.0` is the first with the namespace rating aggregate
(`GET /api/v1/entities/ratings/aggregate`, server `1.3.0` and later). With SDK `0.1.0`, call it
through REST. A server older than `1.3.0` answers 404 for it, and SDK `0.2.0`'s error then names
the server version the method needs.

## Rules

- Breaking changes are not allowed on `/api/v1` after `1.0.0`; additive changes are minor.
- The OpenAPI contract (`docs/openapi.yaml`) and the event catalog are frozen in release
  line 1 for every storage backend and the full SDK surface, so line 2 (Azure Blob, GCS) adds
  no breaking change.
- Deprecated fields and methods keep working, with a warning, for at least one minor release.
- Version bumps and tags happen only in a `release/<version>` PR (see `docs/release.md`).
