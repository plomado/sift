# Requirements and scope

**User outcome.** A person or authorized local program can find evidence across permitted folders without moving source material. A result answers three questions. What matched? Where is it? Why should I trust it?

**Priorities.** P0 is required for the first useful mixed-media release. P1 extends that release. P2 identifies future product work. Proposed implementation defaults can change when measurements justify it. These are requirements, not completed features.

## P0 · Catalog

| ID | Requirement | Observable result |
| --- | --- | --- |
| C01 | Index only explicitly named local directory roots, including mounted read-only shares. Skip hidden directories, symlinks, special files and application library bundles by default. | Dry run enumerates supported counts, exclusions and overlaps without creating catalog records. |
| C02 | Inventory photos (JPEG, PNG, WebP, HEIC), videos (MOV, MP4) and documents (PDF, DOCX, UTF-8 TXT and Markdown). | Every visited file is accounted for as indexed, unchanged, duplicate, excluded, unsupported, partial or failed. Unsupported codecs and encryption have separate reasons. |
| C03 | Identify content by SHA-256 and retain every occurrence, including paths on multiple sources. | Two identical copies produce one searchable asset and two distinct retrievable source references. An edit creates a new version. |
| C04 | Resume interrupted work by asset, page and video sample. Skip unchanged completed stages. | A second pass does no decoding or inference on unchanged files. Changing OCR versions leaves embeddings valid. |
| C05 | Preserve source metadata and confidence through every transformation. | Results include asset and segment identifiers, available source references, extraction method, versions and relevant evidence. |
| C06 | Keep private data independent of the code checkout. | Deleting and cloning the checkout changes no catalog or corrections. Moving the state directory requires no code changes. |

## P0 · Find and inspect

| ID | Requirement | Observable result |
| --- | --- | --- |
| F01 | Filter by media, semantic kind, source, year, capture interval and GPS radius. Combine those filters with literal text and visual queries. | Filters intersect on the same eligible segment, with asset-level capture and location inherited explicitly. |
| F02 | Match objects, activities and themes using compact visual embeddings. | A new phrase ranks existing frames and photos without rereading originals. Source filenames do not count as visual evidence. |
| F03 | Read text in photographs, screenshots, scans and sampled frames. Prefer usable native PDF text. | A phrase match surfaces a snippet and a page, timestamp or image reference. OCR failures remain explicit. |
| F04 | Distinguish receipts, invoices, legal documents and unclassified material across formats. | A photographed receipt matches both `--media photo` and `--kind receipt`. An unrelated file named receipt.pdf cannot qualify on its name alone. |
| F05 | Preserve possible merchant, date, total, currency, document subtype and clause location with field-level provenance. | Uncertain or conflicting values remain candidates. No posting to accounting, legal advice or inferred effective date. |
| F06 | Return precise video sample timestamps and ordered adjacent moments. | Each match deep-links by elapsed time. Nearby results are bounded and distinguish video time from time of capture. |
| F07 | Identify candidate holiday events across years. | Christmas evidence can include visuals, OCR and related captures. A December timestamp alone never confirms a celebration. |
| F08 | Allow human confirmation, rejection and correction without changing the original. | Reindexing preserves the correction, original observation and edit history. A changed file never inherits corrections silently. |
| F09 | Offer CLI JSON and a read-only, loopback HTTP API backed by one engine. | Identical filters against the same snapshot yield the same IDs, order and evidence. |
| F10 | Provide status, capabilities, provenance, error summaries and retry. | A missing model cannot turn into a misleading zero-result visual search. A working text index remains usable. |

## P1 · Context

- Import an explicit Apple Photos metadata export with library identifier, asset UUID, albums, people labels and date precision. Distinguish original, adjusted, Live Photo companion and cloud-only assets. Do not traverse a live Photos database.
- Add scene-change sampling, optional compact speech transcription, time-aligned subtitles, multipage TIFF, spreadsheets and presentation slides. Treat transcripts and visible text as different fields.
- Support user-defined places, authorized people labels, curated event groups, visual near-duplicate suggestions and an annual coverage report with explicit gaps. Keep technical quality, personal significance and selection history independent.
- Provide read-only, revocable client scopes and an export manifest for film editors. Segments reference source IDs, hashes, page numbers or in/out timestamps. A client explicitly requests original access separately.

## P2 · Further clients

A desktop viewer, MCP adapter, film sequencing, personal stories, additional family archives and provider-specific connectors can build on the contracts. Each connector needs explicit scope, revocation and removal rules. Cross-person matching, identity recognition, emotional scoring and autonomous collection of messages are outside the first release.

## Constraints

No original edits, automatic deletion, cloud inference, implicit account access, large language model, public listener or telemetry. No claim that a match is emotionally significant, legally binding or a verified expense. Do not require a server, GPU, Docker, subscription or continuous network access for CLI operation.
