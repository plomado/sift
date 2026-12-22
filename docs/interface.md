# CLI and API contract · draft v0.1

For implemented behavior, see [0.1 setup](setup.md) and [known gaps](verification.md). This document includes future commands. Model installation, retry as a separate command, corrections, profile management and source administration remain planned. The binary is `sift`. Use a library call in-process for the CLI, including when no server is running. HTTP clients opt into `sift serve` separately. [OpenAPI](../contracts/openapi.json) specifies the read surface.

## Commands

| Invocation | Contract |
| --- | --- |
| `sift doctor` | Explain capabilities, versions, limits, runtime locations and missing dependencies. Redact local paths in shared reports. |
| `sift models install <profile>` | Explicit download or offline import with manifest verification. |
| `sift index --source <alias> --root <dir> [--dry-run] [--verify] [--stride-ms 5000]` | Inventory and index a selected folder. Dry run is nonmutating. Verify rehashes unchanged files. |
| `sift status` | Per-source availability, latest successful scan, last run counters, coverage and backlog. |
| `sift retry --source <alias>` | Requeue eligible failed jobs without replaying completed stages. |
| `sift search [filters] [--json]` | Search without opening source files. One JSON object on stdout. |
| `sift why <hit_id>` | Return evidence, rule or model version, competing labels and applicable decisions. |
| `sift nearby <hit_id> --seconds 30` | For a frame use the same video timeline. For a photo use known capture times. No timestamp means an explicit unavailable result. |
| `sift correct <hit_id> --field kind --set receipt` | Append a decision against the selected asset or segment. Support rejection and reset with history. |
| `sift source disable <alias>` | Hide the source from new queries immediately. |
| `sift source forget <alias>` | Preview impact. Require a separate explicit confirmation. Never remove source files. |
| `sift serve [--port 7318]` | Start a read-only service on 127.0.0.1. Refuse a non-loopback bind. |

Global `--home` and `--profile` choose state explicitly. Machine output uses UTF-8 JSON on stdout and diagnostics on stderr. No ANSI in JSON. Empty success is exit 0, invalid input 2, unavailable dependency 3, partial indexing 4, permissions 5, unexpected failure 1. Preserve completed work on interrupt and exit 130.

## Search correspondence

Each CLI option maps to the same snake_case key in the search request. The `--near LAT,LON,KM` convenience syntax maps to `near` with `lat`, `lon` and `km`. Dates use ISO calendar dates and a half-open interval. With `--year` use capture-local time and exclude unknown years. `--text` is a literal phrase. `--visual` ranks image and frame content. `--kind` selects a supported document label. `--theme` selects an inferred or confirmed event. `--source` restricts occurrence visibility. `--limit` defaults to 25, maximum 100. `--cursor` continues a snapshot. No filters lists the most recent captures with bounded pagination.

```sh
sift search --kind legal --text "automatic renewal" --limit 5 --json
sift search --media photo --kind receipt --text "Northline"
sift search --media video --visual "opening presents" --year 2019
sift search --theme christmas --year 2019 --near 35,-80,25
```

The first query maps to `POST /v1/search` with this invented request.

```json
{"kind":"legal","text":"automatic renewal","limit":5}
```

```json
{
  "snapshot":"snap_12",
  "coverage":"complete",
  "warnings":[],
  "next_cursor":null,
  "hits":[{
    "hit_id":"hit_42",
    "asset_id":"asset_a",
    "segment_id":"seg_7",
    "media":"document",
    "kinds":["legal"],
    "sources":[{"alias":"archive","path":"demo/lease.pdf","available":true}],
    "locator":{"type":"page","page":7},
    "captured_at":null,
    "evidence":[
      {"method":"native_text","version":"parser-1","field":"text","excerpt":"Section 8. Automatic renewal requires written consent."},
      {"method":"rule","version":"legal-1","field":"kind","excerpt":"Lease agreement • parties • governing law"}
    ]
  }]
}
```

Paths are relative to the authorized source. A hit ID must keep resolving to its exact segment within the retained generation. If history has been purged, return an explicit not-found error. Stable asset IDs survive path changes.

## Service boundary

- Authenticate all endpoints with a per-profile bearer token held outside the repository. Reject unauthorized callers before catalog lookup. Forbid wildcard CORS, enforce expected Host, refuse cross-origin browser requests, disable access log bodies and return `Cache-Control: no-store`.
- Search uses POST to avoid disclosing queries in URLs. It never mutates the index. No endpoints for indexing arbitrary paths, arbitrary SQL, launching processes, serving files, or downloading originals.
- Unknown parameters and incompatible combinations are errors. Limit request size, concurrency and execution time. An expired cursor returns 409. Missing visual support returns 503. Partial coverage returns 200 with explicit warnings.
- Keep additive fields compatible within v1. Clients ignore unknown response keys. Require a new major contract for changed units, field meaning or removal. Use the same fixtures for the CLI, in-process calls and HTTP tests.
