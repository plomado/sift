# Acceptance plan

All rows below are proposed tests. No application performance or recognition result is claimed. Use a deterministic generator outside the checkout, record its seed and expected manifest, and keep its outputs in a disposable directory separate from runtime state. Use only invented entities. Never source tests from private photos, receipts or contracts.

## Mixed-media scenario pack

| Test | Arrange and act | Passing observation | Requirements |
| --- | --- | --- | --- |
| A01 | Create two source roots plus an unrelated sibling. Include hidden paths, a symlink loop, an escape link, a file with terminal controls and a simulated library bundle. Dry-run one root. | No reads outside scope, no catalog writes, safe escaping, consistent counts. | C01–02 |
| A02 | Add two byte-identical JPEGs on different roots. Rename one. Edit one byte-valid copy at the old path. | One asset before edit, two sources, then a new asset with no inherited manual decisions. | C03, F08 |
| A03 | Interrupt after page three of a ten-page PDF and during a video job. Resume twice. | Completed work is not repeated, no duplicated segments, final counts match a clean run. | C04 |
| A04 | Unmount the second root, scan an empty mount point, then reconnect. Disable and forget only the second source. | Distinct unavailable vs removed states, no accidental purge, surviving duplicate still resolves, no disabled path leaks. | C03, C05 |
| A05 | Move code and state independently. Attempt an overlapping state path and symlink into checkout. Compare original hashes and Git status. | Valid moves work. Unsafe paths fail before writes. No originals change. No state or generated fixtures enter Git. | C06 |
| A06 | Create photos with known EXIF dates, offset crossing New Year, no date, no GPS, a valid zero coordinate, and neighboring points across ±180°. | Capture-local year and radius filter correctly. Unknowns are never fabricated from file modification time. | F01 |
| A07 | Query a novel visual phrase after taking source media offline. Include an irrelevant image named after the query. | Rankings use cached vectors. No source reads, filename boosts or full re-embedding. | F02 |
| A08 | Mix native text page one, scanned receipt page two and a blank page three. Query the merchant. | Page two only, OCR evidence, original page locator. Duplicate native/OCR spans do not double-count. | F03–05 |
| A09 | Photograph an invented receipt showing USD 38.00 subtotal, 4.18 tax, 42.18 paid and 7.82 change. Add a similarly formatted unpaid invoice. | Paid receipt returns 42.18 with evidence. No subtotal, change or invoice substituted. Both photo and receipt filters work. | F04–05 |
| A10 | Create a seven-page sample lease with automatic renewal on page seven, a newsletter footer mentioning law and a blank receipt.pdf. | Clause returns page seven with excerpt. The unrelated items remain unclassified. | F03–05 |
| A11 | Mix a DOCX table, UTF-8 note, misleading extension, password-protected PDF, corrupted image and unsupported video codec. | Ordered locators, actionable reason codes and healthy batch completion. Never manufacture a page or bypass encryption. | C02, F10 |
| A12 | Build a rotated variable-rate movie with nonzero stream start. Display a test card from 75–85 s. Add a 1 s shot between samples. | Hit falls within the long shot. Nearby uses presentation timestamps. Report stride and do not claim complete coverage for the short shot. | F03, F06 |
| A13 | Compare a Christmas tree, presents, nearby breakfast, unrelated December commute, November retail display and missing year. | Distinguish visual matches, event candidates and neighbors. No date-only confirmation. Missing years report unknown coverage. | F07 |
| A14 | Reject an inferred label, change the rules, rerun and restore a backup elsewhere. | Rejection survives. History and competing observations are inspectable. Reset is explicit. | F08 |
| A15 | Send each search through CLI JSON, query library and authenticated HTTP on one snapshot. Page through ties. Change the index and resume an old cursor. | Equivalent ordered IDs, locators, evidence and warnings. No skipped or repeated ties. Stale cursor returns 409. | F09 |
| A16 | Remove a model, disable network, run with missing OCR, exhaust disk budget and retry. | Metadata remains searchable. Missing capabilities, incomplete coverage and empty success are distinguishable. | C04, F10 |
| A17 | Try unauthenticated calls, wrong profile, non-loopback bind, arbitrary path input, SQL-like terms, invalid bounds and large payloads. | No data exposure. Requests fail safely or search for literals. No state mutation or unauthorized network access. | C01, C06, F09 |
| A18 | Test two profiles sharing a duplicate and change one profile's decisions. Search and compare logs. | No evidence, names, paths, GPS, counts, credentials or query contents cross profile boundaries or appear in ordinary logs. | C05–06, F08–09 |

## Recognition evaluation

Use two sets. Synthetic tests verify mechanics, locators and adversarial negatives. A separately authorized, locally labeled holdout evaluates retrieval on realistic material. Never publish private evidence. Do not tune on the holdout. Keep copies, events and neighboring frames from a single source in one split.

- Report precision and recall per document kind, confusion matrix, abstention rate and field exact match on legible examples. Treat an invented amount or unsupported currency as a critical failure. Start with a proposed 95% precision gate for automatically suggested receipt and legal labels, at least 50 predicted positives per class. Report sample size and uncertainty. Otherwise keep labels in review.
- Measure visual Recall@10 and nDCG@10 for at least 30 predeclared queries including objects, holiday distractors and rare activities. Compare compact models on identical inputs. Preserve the faster candidate when quality is tied. Never claim superiority to Apple Photos without a paired evaluation.
- Measure OCR character error rate and exact phrase hit rate on clean, rotated and degraded scans separately. Measure video recall only for shots covered by the sampling schedule, and also report the fraction missed by sampling.
- Human corrections and source integrity require exact results. A destructive write, unscoped read, unauthorized disclosure, hidden partial result or lost correction blocks release regardless of averages.

## Performance experiments

Run cold and warm separately. Record CPU, acceleration, RAM, storage, versions, thread count, image dimensions, media duration, pages, enabled stages, retry counts and time spent on I/O. Use three repeated runs and report throughput, peak resident memory and query p50/p95. Report model-only inference separately from complete ingestion.

| Workload | Initial target to test |
| --- | --- |
| 10,000 unchanged files | Zero decode, OCR or embedding jobs on repeat |
| 1,000 local JPEG previews | At least 20 images/s including decode and embedding, with OCR disabled and disclosed |
| 100,000 searchable segments | Warm p95 under 50 ms for metadata, under 250 ms for top-25 visual results including query encoding |
| 100 rendered scan pages and 30 min of video | Establish pages/s, video minutes/s, sample coverage and failure rates before setting targets |
| Mixed workload on 4 vCPU and 8 GiB | Stay within a proposed 3 GiB worker budget with bounded queues. Compare 1, 2 and 4 workers. |

Repeat on a mounted share and Apple Silicon separately when authorized. A result on Forge does not predict either. Record failures and missing capabilities with the same prominence as passing measurements.
