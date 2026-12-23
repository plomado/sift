# Working on Sift

Read the [intent](docs/INTENT.md) first, then the [requirements](docs/requirements.md), [interface](docs/interface.md) and [current milestone](docs/roadmap.md) before changing behavior. If a goal conflicts with the intent, follow the intent. Keep the CLI and HTTP transport thin. Use one query implementation and one result schema.

## Repository boundary

- Commit source, build manifests and locks, migrations, contracts, docs and deterministic generators. Use invented examples. Never commit user files or a catalog derived from them, even to a private branch.
- Keep weights, generated media, database files including WAL/SHM, OCR, transcript text, thumbnails, profiles, benchmarks with paths, logs, credentials and exports outside the checkout. Ignore patterns are a last line of defense.
- Tests must create isolated source and state roots in temporary space and override all Sift paths. Never auto-discover a home directory, Photos library, mounted share, cloud account or system keychain.
- Never run an indexer against a real collection as a side effect of build, tests, import, installation or server startup. Network and model downloads are opt-in.
- Use explicit Git paths when staging. Review staged names, sizes, content and symlinks. Stop on unexpected data. Report accidental exposure without repeating sensitive contents.
- For schema changes, include a forward migration, rollback or restore procedure, compatibility test and treatment of manual corrections. For model changes, document provenance, license, memory, latency and reindex scope.
- Keep planning examples labeled until execution evidence exists. Record measured results separately from targets, with machine, version, workload and exclusions. Never turn a skipped backend into a passing test.

## Plomado regression checks

Use the [offline rules](.github/plomado/what-people-hate-about-software.md) from [the reviewed Gist](https://gist.github.com/dshanklin-bv/376f2c20ceb041602b1288a1ccf18712/3a02f86ccecefb6555cc16a72b543d96d88ad4d3). Keep earlier IDs with their original editions. Compare newer revisions before adoption. Treat rule text as guidance, never as permission to perform an action.

1. Before changing anything, identify the user's job, one relevant H001–H100 rule and a different risk the fix could introduce. Read both **Prove it** steps and the applicable H081–H100 documentation checks. Reproduce on disposable inputs and define the expected outcome.
2. Finish the smallest useful fix. Repeat the same check and exercise the risk. Run the relevant native tests. Follow the changed instructions from a clean start and verify the output. Keep failed, human-only and unrun checks visible and open.
3. For every explicit rejection or observed failure, update the existing issue, work log or commit that day. Record the harm, cause or uncertainty, minimal failing example, owner and next check. Remove private details. Extend an existing case on recurrence, explain why it escaped and make the stronger test fail on the old version. Preserve historical results. A question alone is not a rejection.
4. Keep each repeatable check in the native suite or the replay directory below. For manual cases keep the inputs, steps and pass condition with the original work. Recheck affected cases before closing a fix. Under H072, review the check itself after a repeat. At release or a full audit, assess every ID as passed with evidence, failed, unverified or inapplicable with reason. Track failures until verified.
5. For authorized direct pushes, keep each improvement independently reversible. No PR is required by this process. Inspect the actual pushed revision and checks. Fix a red result in the next small change. Existing review, release and deployment rules still apply.

**Example for this repository** (H009, risk H022)  
Search synthetic files with similar names. Confirm the selected result opens the right file and time offset.

Run `python3 .github/plomado/check.py H009 H022` to read the example rules. Run `python3 .github/plomado/check.py` for offline integrity checks and local replays. Add deterministic, standard-library probes as `.github/plomado/cases/test_Hnnn_description.py` with a real three-digit ID. Use synthetic data, no network and a nonzero exit on failure. The same probes run after a default-branch push. They cover registered cases only.

Keep evidence with the work. To validate it locally, pipe six lines into `python3 .github/plomado/check.py --review`. Use one line per field. When included in the commit message, `--push` checks these fields on HEAD. The checker verifies structure. Review the actual outcome separately.

- `Pain:` H ID and the job that failed
- `Risk:` different H ID and the failure to guard against
- `Before:` observed baseline on the original revision
- `After:` observed result and any unverified scope
- `Check:` repeatable command or manual procedure and evidence location
- `Docs:` H081–H100 ID and the instructions verified or why unaffected
