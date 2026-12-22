# Architecture decisions

## One engine, two transports

Build a Rust workspace for the engine and thin CLI. Use SQLite with FTS5 on a local disk, bounded worker queues, and a loopback-only HTTP adapter. Start with exact cosine scoring over filtered embeddings. Consider an approximate index only after measuring recall and latency against the exact baseline. No dependency on a continuously running service.

```mermaid
flowchart TD
    A[Read-only source roots] --> B[Inventory and identity]
    B --> C[Durable job queue]
    C --> D[Image and video workers]
    C --> E[Document workers]
    D --> F[Evidence writer]
    E --> F
    F --> G[(Private catalog)]
    H[Operator corrections] --> G
    G --> I[Query and explanation engine]
    I --> J[CLI]
    I --> K[Read-only local API]
```

Indexing is an explicit CLI operation. The server opens the selected catalog read-only. It cannot start scans, resolve arbitrary paths, modify documents or download models.

## Planned source tree

| Path | Responsibility | Forbidden dependency |
| --- | --- | --- |
| `crates/core` | IDs, media, observations, query and result types | HTTP, CLI, file traversal |
| `crates/catalog` | SQLite, migrations, FTS, leases, transactional writes | Model runtimes |
| `crates/ingest` | Discovery, hashing, change detection, work graph | Public network |
| `crates/extract` | Format adapters and isolated worker protocol | Direct database writes |
| `crates/retrieve` | Filters, ranking, context and reasons | Transport-specific logic |
| `crates/cli` | Commands, exit status, output and operator settings | Independent query implementation |
| `crates/http` | Auth, bounds, pagination and OpenAPI adapter | Filesystem discovery or writes |
| `tools/fixtures` | Deterministic generators that take an external output path | Personal archives |
| `contracts` and `docs` | Versioned public conventions and decisions | Real data or machine configuration |

These paths describe the intended workspace. Create each crate only when its first executable test lands. Use a small Python or native worker for codecs or ONNX when that avoids duplicating reliable libraries. A worker receives bounded input and produces typed observations. The coordinator owns authorization and writes.

## Physical separation

Use an explicit `--home` override, then `SIFT_HOME`, then the platform's local application-data directory under `plomado/sift`. Never default to the working directory. Put installable code in a different tree. For example, a disposable Forge test uses three siblings.

| Location | Contents | Retention |
| --- | --- | --- |
| `/workspace/plomado/sift` | Git checkout | Source only |
| `/workspace/sift-fixtures` | Generated test inputs | Discard after the run |
| `/workspace/sift-data` | Test state, models and cache | Independent of Git |

Within the state root, separate `profiles/<id>/catalog.sqlite3`, `profiles/<id>/corrections`, `profiles/<id>/cache`, `profiles/<id>/run`, `models/<digest>` and `exports`. The corrections directory holds explicit backups, while the catalog transaction log is authoritative during operation. Private tokens use the OS credential store or an owner-only external file. Never put them in Git, CLI arguments, example output, or access logs.

- Resolve symlinks and canonical parents before creating anything. Reject equal, ancestor or descendant overlaps among checkout, runtime state and indexed roots. Reject an in-repository path even through a symlink. Fail closed if a configured root cannot be resolved. Never follow directory symlinks by default.
- Keep state owner-only (0700 directories and 0600 files on POSIX, equivalent user ACLs elsewhere). Use local disk for SQLite and derived vector files. A network share can supply originals.
- Isolate profiles. Restrict results to permitted source occurrences before scoring, deduplication and counting. Never reveal a second source's paths, text or counts through a shared content hash.
- Test code and data relocation separately. No absolute developer paths in tracked configuration. A clean checkout needs no state for help or contract tests.
- Back up the catalog, manually authored evidence and configuration. Rebuild previews, embeddings and other caches. A fresh scan alone cannot restore corrections.

## Execution and recovery

1. Validate roots and optional dependencies, report missing capabilities, then open a source session with a stable device marker.
2. Enumerate regular files, record inventory, hash new or changed byte streams and verify the file identity before and after reading. Retry a moving target. Never publish observations under an unverified hash.
3. Enqueue independent jobs for metadata, native text, OCR, frame sampling, embeddings, classification and event proposals. Prefer native text and cheap metadata. Allow search after each transaction.
4. Use bounded concurrency and a single catalog writer. Lease jobs with expiry and heartbeat. Commit observations and completion together. A killed worker releases unfinished work by expiry, without losing completed pages.
5. Search readers use consistent snapshots. Build a changed model's index in a new generation. Validate and atomically switch generations only at completion. Retain the previous generation for rollback within the storage budget.
6. On low disk space stop taking new work, close safely and report required space. On an offline source mark coverage partial. Missing data never implies authorization to delete.

## Hostile input and privacy

Treat filenames, text, metadata and parser output as untrusted data. Bind SQL parameters, quote literal FTS terms, escape terminal controls, never run embedded macros or instructions, and pass decoder arguments without a shell. Disallow external references and network fetches. Set per-job time, pixel, page, frame, memory and archive expansion limits. Record a limit hit as partial. Isolate untrusted decoders with restricted filesystem and network access before accepting external libraries.

Default logs contain counts, stage, duration and opaque IDs. Query strings, snippets, GPS and paths are private. Never send them to telemetry. The local index contains sensitive information in plaintext unless protected by the host's storage encryption. Protect its backups equally. A loopback listener alone is insufficient access control.
