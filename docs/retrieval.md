# Extraction and retrieval

## Cost order

1. Read metadata and native text. Expose filters immediately.
2. Run OCR on photos, screenshots, sampled frames and pages without usable text. Record resolution and language. Detect mixed pages with embedded scans and sparse headers. Avoid duplicating overlapping native and OCR spans.
3. Encode oriented image previews and video frames once. Benchmark compact CLIP ViT-B/32 quantized ONNX against SigLIP 2 Base on identical examples. Choose by measured retrieval quality, wall time, memory and supported redistribution terms. No caption generation in the hot path.
4. Classify from evidence and build context groups. Recompute only affected groups after changes. A new visual query encodes the query once and searches stored vectors.

Download weights only through an explicit command. Pin upstream repository, immutable revision, file hashes, license, processor settings and tokenizer. Reject mismatches. Support offline import of a verified bundle. Report `capability_unavailable` when a requested backend is missing. An empty semantic index is a coverage issue, not proof that nothing matched.

## Media handling

| Input | Processing | Locator |
| --- | --- | --- |
| Photo | Apply EXIF orientation in memory. Extract actual camera time, dimensions, GPS and offset. Preserve unknowns. OCR before shrinking to encoder size. | Whole image, optional normalized box |
| Video | Read stream metadata and rotation. Sample the first frame and at a configurable stride, initially 5 seconds. Use decoded presentation time relative to stream start. Merge repetitive adjacent matches for display but retain sample evidence. | Milliseconds and sample interval |
| Native PDF | Extract text and geometry per page. Fall back on OCR for absent, broken or image-dominant content. | Page and optional bounding box |
| Scanned receipt or legal file | Rotate, render within pixel limits, OCR and preserve line order and spans. | Page or photo and line reference |
| DOCX | Read ordered paragraphs and tables. Do not resolve external links or execute embedded objects. | Paragraph or table ordinal, never fabricated page number |
| Text | Decode UTF-8, record normalized search text with original offsets. | Line range |

A five-second stride can miss a two-second shot. Expose that interval with the hit. A later dense pass on a chosen window can refine it. Frame OCR does not imply understanding spoken words.

## Document classification

Media type describes the container. Kind describes the evidence. Keep segment and asset labels distinct in a mixed packet. Apply a phrase filter and a kind filter to the same segment unless a documented multi-page relationship connects them.

| Kind | Supporting evidence | Confounder to test |
| --- | --- | --- |
| receipt | Merchant header, paid or tender marker, line items, subtotal, tax, final amount, change, transaction time | An invoice with a total and outstanding balance |
| invoice | Invoice identifier, bill-to, amount due, payment terms and due date | A paid invoice that also proves payment |
| legal | Agreement heading, identified parties, obligations, numbered clauses, governing law, signature blocks | An email mentioning a lawyer or boilerplate footer |
| unknown | Weak, contradictory or unreadable evidence | Misleading filenames and blank pages |

Start with versioned rules. Require either a strong type-specific cue and independent supporting evidence, or human confirmation. Store the matching spans, negative evidence and decision version. Permit multiple supported labels. Use a review state for ambiguity. Never infer a receipt from the word total, a contract from a single signature or an expense from a receipt.

Preserve raw values. For money use decimal strings and explicit currency when available. Do not invent currency from a symbol alone. Distinguish subtotal, tip, tax, total, balance, paid amount, discounts and refunds. Store conflicting candidates separately. Keep transaction, due, signature, effective and capture dates in distinct fields. A clause hit is an excerpt, never a computed legal deadline.

## Christmas and context

Use a positive prompt set such as decorated tree, family opening presents and Christmas morning. Include hard negatives such as a retail display, generic winter scenery and a birthday party. Combine visual evidence with OCR and local capture calendars. Use a configurable neighborhood of 30 minutes and, when available, 250 meters for candidate group membership. Bound total event duration and reject impossible travel. Unknown timezone or location lowers certainty and must remain visible.

Example acceptance sequence. A decorated tree and gift opening establish a candidate event. A nearby breakfast photo may appear under related captures with the reason and its anchors. It must not acquire a direct Christmas-tree label. A store display in November may match the visual phrase but does not establish a family celebration. A manual rejection suppresses the proposed event. Annual summaries count distinct assets and show missing years as unknown coverage.

## Query plan

1. Resolve profile, enabled sources and snapshot. Apply hard media, kind, time, place and authorization filters. Use capture-local year. Unknown dates fail an explicit year filter.
2. Match literal phrases using parameterized FTS with escaped tokens. Restrict the text candidate set before visual ranking when both requirements are present. Keep full source paths outside the visual encoder.
3. Compare normalized query and segment vectors. Return top-k nearest candidates with cosine similarity and model version. A nearest neighbor is a ranking, not a positive classification. Mark low evidence separately. Visual-only queries do not silently expand to event neighbors.
4. Sort text-only hits by relevance, visual hits by cosine, and filtered listings by capture time descending with unknowns last. Break ties by stable asset ID then segment ID. Bind cursors to query, snapshot and scope. Reject stale cursors explicitly.
5. Return matched fields, snippets, selected locators and reasons. Show related moments separately. Keep no-hit, incomplete coverage and unavailable backend distinct.
