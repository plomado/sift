# Sift v0.1.0

**Developer preview** for Apple Silicon and Linux x86-64. Search local photos, video frames and document pages by text, location or visual similarity. The CLI and read-only local API share the same catalog.

- Download the archive for your machine and `SHA256SUMS`. Verify the archive before extracting it, then read `INSTALL.md` inside.
- Indexing needs Python 3.12 and pinned dependencies. OCR needs English Tesseract. Visual search uses separately downloaded model files.
- Previous development builds using extract-1 need a fresh catalog. Keep the old catalog and originals intact. Use a different `SIFT_HOME`, reindex and check `sift status`.
- Use trusted inputs only. Catalogs contain private plaintext. Receipt and legal labels are suggestions. The Mac build has an ad hoc signature and no Apple notarization.
