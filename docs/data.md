# Data model and lifecycle

All IDs are opaque outside the profile. Paths are occurrence attributes. They are never primary keys for an asset. Use UTC for processing times. Preserve raw capture time, timezone offset if known, precision and source separately.

## Logical records

| Record | Key and important fields | Invariant |
| --- | --- | --- |
| Source | source_id, alias, canonical root, device marker, enabled, last complete scan | Rebinding requires an explicit operator command. |
| Scan | scan_id, source_id, started, completed, coverage, reason, counters | Partial scans cannot mark unseen paths missing. |
| Occurrence | occurrence_id, source_id, relative path, native file ID, length, mtime_ns, last_seen, availability | Unique current path per source. Keep version history. |
| Asset | asset_id, sha256, byte count, detected format, media, first_seen | One immutable byte identity per profile. Confirm suspected collisions before linking. |
| Version | occurrence_id, asset_id, valid_from, valid_to | At most one current asset per occurrence. |
| Segment | segment_id, asset_id, locator, sample policy, start_ms, end_ms, page, ordinal | Unique for an asset and locator policy. Use 1-based PDF pages, 0-based video milliseconds, or whole image/document. |
| Observation | observation_id, target, field, typed value, method, version, evidence references, score type, score, observed_at | Preserve raw, extracted and inferred values separately. Never use 0 as a missing timestamp or GPS sentinel. |
| Text span | span_id, segment_id, method, text, character range, optional normalized bounds, language | Search snippets map back to a span, page or frame. |
| Embedding | segment_id, model digest, preprocessing digest, dimensions, dtype, normalized vector | Compare vectors only in the same embedding space. |
| Event | event_id, proposed label, start, end, time basis, rule version, status | Membership carries independent evidence and can be rejected. |
| Decision | decision_id, target, field, action, old observation, new value, author, timestamp, supersedes | Append-only correction history. A rejection survives reprocessing. |
| Job | job_id, asset_id, stage, segment key, settings digest, state, attempt, lease, error code | Idempotency key covers stage, input, implementation and configuration. |

Use foreign keys and transactionally maintained FTS rows. Index capture time, kind, occurrence availability, source, stage status and asset hash. Use a spatial bounding box then an exact distance for GPS. FTS and optional vector indexes are derived, versioned and rebuildable.

## Identity and correction cases

- **Copy.** A copied file creates an occurrence, reuses the asset and preserves both source references. Default search returns one hit per matching segment and its authorized occurrences.
- **Rename.** Reconcile a stable native ID when available, then confirm content. Otherwise create a new occurrence and retire the old path only after a complete scan. An identical hash cannot disambiguate two separate renames.
- **Edit in place.** Close the prior version and attach the new asset at that path. Keep earlier evidence available to history queries. Offer possible correction carryover for review, never apply it silently.
- **Read outage.** A different volume mounted at the same location, an empty mountpoint or a permission failure must not make all files disappear. Require a matching device marker and successful enumeration before reconciliation.
- **Conflicting observations.** Preserve all candidates. Latest active human decision wins for the corrected field. A rejection suppresses the corresponding value until explicitly reset. Source claims outrank filename guesses. Never present model similarity as probability.
- **Removal.** Disable hides a source immediately. Forget shows an impact preview, requires explicit scope and removes paths, text, previews, vectors, dependent event links and caches no longer referenced by any authorized occurrence. Explain backup retention. Never delete originals. Distinguish logical removal from secure erasure.

## Rebuild matrix

| Change | Invalidate | Retain |
| --- | --- | --- |
| New theme phrase | Cached ranking for that query | Image and frame vectors |
| New OCR backend | Affected OCR, FTS spans and dependent fields | Native text, image vectors, manual decisions |
| New image encoder | Embeddings and derived visual ranks | Metadata, OCR and decisions |
| Different frame interval | Video sample set and dependent observations | Original streams and unchanged matching samples |
| Changed source alias | Alias and display layer | All content evidence |
| Corrected capture time | Temporal groups and year filters | Raw EXIF, OCR and visual results |

## Recovery requirements

Require an application schema version and refuse newer unsupported catalogs. Snapshot with SQLite's backup API including committed WAL data, verify the snapshot, migrate in a transaction and run integrity checks. On failure keep the original recoverable and provide an explicit restore path. Verify restore in a separate directory by comparing active decisions, asset counts and deterministic query results. Record model versions and rule versions so a rebuild can explain ranking changes.
