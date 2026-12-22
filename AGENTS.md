# Working on Sift

Read the [requirements](docs/requirements.md), [interface](docs/interface.md) and [current milestone](docs/roadmap.md) before changing behavior. Keep the CLI and HTTP transport thin. Use one query implementation and one result schema.

## Repository boundary

- Commit source, build manifests and locks, migrations, contracts, docs and deterministic generators. Use invented examples. Never commit user files or a catalog derived from them, even to a private branch.
- Keep weights, generated media, database files including WAL/SHM, OCR, transcript text, thumbnails, profiles, benchmarks with paths, logs, credentials and exports outside the checkout. Ignore patterns are a last line of defense.
- Tests must create isolated source and state roots in temporary space and override all Sift paths. Never auto-discover a home directory, Photos library, mounted share, cloud account or system keychain.
- Never run an indexer against a real collection as a side effect of build, tests, import, installation or server startup. Network and model downloads are opt-in.
- Use explicit Git paths when staging. Review staged names, sizes, content and symlinks. Stop on unexpected data. Report accidental exposure without repeating sensitive contents.
- For schema changes, include a forward migration, rollback or restore procedure, compatibility test and treatment of manual corrections. For model changes, document provenance, license, memory, latency and reindex scope.
- Keep planning examples labeled until execution evidence exists. Record measured results separately from targets, with machine, version, workload and exclusions. Never turn a skipped backend into a passing test.
