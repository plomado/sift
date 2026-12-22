# 0.1 verification · Forge

Local Linux developer preview. CPU only, four exposed virtual CPUs, approximately 8 GiB RAM. Measured on a small generated test set. These are smoke and regression checks. For a later run on real public inputs, see [the macOS evaluation](public100.md). Neither run evaluates personal collections or network storage.

## Recorded end-to-end run

[Acceptance script](../tests/accept.py) · [Generator](../tools/fixtures.py) · [Reproduction steps](setup.md)

| Check | Observed |
| --- | --- |
| Catalog | 100 visited, 90 distinct valid files, five additional exact copies, five expected corrupt inputs. 157 searchable segments. SQLite integrity check OK. |
| Full indexing | 22.683 s with English OCR, quantized CLIP, five-second video sampling, file reads, hashing and database writes. |
| Repeat | 50 ms with a deliberately unavailable Python executable. All 95 valid occurrences reused, five cached errors disclosed. |
| Receipt search | 15 of 15 returned candidate USD 42.18. Seven scans were located on page two. Four unpaid invoices and six newsletters remained separate. |
| Legal search | Ten of ten matched the clause. Five PDF hits pointed to page seven. Five DOCX hits were document-level. |
| Video | Fifteen of fifteen checkpoint labels located at 5,000 ms. Adjacent samples appeared at 0 and 10,000 ms. |
| Visual ranking | The first ten results for each of four prompts matched its generated class. These use small variations of four illustrations, not independent photographs. |
| HTTP timing | 20 warm loopback queries per case. Legal-kind filter median 1.29 ms, p95 1.48 ms. Visual top ten median 6.22 ms, p95 6.83 ms. Excludes server and model startup. |
| Recovery | Terminated a separate OCR run after one video committed. Restart reused it and processed 14 more. All 15 checkpoint results present. |
| Integrity and transport | Source hashes unchanged. CLI and API returned identical tested results. Checked missing auth, wrong origin, oversized and invalid requests, stale cursor, rename, offline root and independent state directories. |
| Build | Release build, five Rust tests, strict Clippy, and the mixed-media integration test passed. |

Development measurements on separate newly created catalogs using the same test design were 0.813 s without OCR or embeddings, 6.322 s with embeddings alone, and 15.823 s with OCR alone. Single runs, no cache flush. Native extraction includes decoding. OCR dominated this workload. The initial development build had a tokenizer API mismatch at query time. The dependency is now pinned and doctor exercises a text encoding. Final visual figures are from the corrected build.

## Boundaries of the preview

- One Rust binary and embedded Python worker. Unix-only so far. SQLite and FTS5 store metadata and text. Ranking uses exact cosine over stored vectors. Candidate preparation and sorting are in memory and can grow with the archive. The HTTP server handles requests serially. No large-library or concurrency guarantee.
- The image model is compact CLIP. A SigLIP comparison is outstanding. `--theme` is an alias for visual ranking with a warning. No event confirmation, identity detection, subtitles, audio transcription or personal significance inference.
- OCR runs on images, sampled frames and PDF pages with no native text. Mixed scanned pages with native headers can be missed. English only. Document labels and total candidates use conservative heuristics. Review originals. No correction history, accounting export, legal interpretation or multi-page clause linking.
- Resolution is a file, PDF page or sampled frame. DOCX results refer to the whole document. File extension selects the decoder. Corrupt inputs report parser errors. Default sample stride 5 s. Limits include 500 samples per video, 300 PDF pages, 180 s per worker request and 20 s per OCR call. Limits or crashes can require retry. A partially processed file restarts from the beginning.
- Resume works per committed file. `--verify` bypasses stamp caching, rehashes known content and retries failures. Known hashes are reused. The duplicate counter during verification or moves includes reused hashes. `duplicates` lists actual current groups. Missing paths are hidden after a complete scan. Historical extraction data can remain on disk. No automated purge or secure erasure.
- One trust boundary per state directory. No profile manager, access scopes or OS sandbox. Sources must be trusted and stable during scans. Use a separate empty state directory for schema or model changes. Schema v1 initializes an empty catalog only and refuses unknown versions. Restore a stopped catalog by restoring the entire state directory from a private backup. No original media is needed to roll back the program.
- The longer [acceptance matrix](acceptance.md) remains a release plan. This run does not certify all 18 scenarios, photo recognition accuracy on personal archives, shipping readiness or superiority to Apple Photos.
