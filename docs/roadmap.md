# Build sequence and decision register

**Current state · planning.** The repository defines intended behavior and an HTTP schema. No production indexer, service, model evaluation or personal data integration has shipped. Each work package below should produce a reviewable commit or PR with its own test evidence.

| Order | Work package | Depends on | Exit evidence |
| --- | --- | --- | --- |
| 0 | Contracts and scope | None | Validate OpenAPI and example payloads, link every P0 requirement to at least one scenario, verify checkout is source-only. |
| 1 | Workspace, CLI, configuration and catalog | 0 | Help and doctor work offline. Dry-run and inventory handle duplicates, moves, partial scans and isolation. A01–A05. |
| 2 | Useful search without models | 1 | Index native documents, metadata and GPS. Implement shared search, status, why, JSON output, read-only HTTP, auth and cursor tests. A06, A10–A11, A15, A17–A18 with native content. |
| 3 | Document intelligence | 2 | Add OCR, typed fields, evidence rules, corrections, conflict review and restoration. A08–A11 and A14. |
| 4 | Visual retrieval | 2 | Compare two verified small encoders, choose an offline model profile, ship visual ranking and missing-backend diagnostics. A07 and A16. |
| 5 | Video and context | 3, 4 | Share image processing with time-addressed video samples. Add nearby, event evidence and Christmas retrieval. A12–A13. |
| 6 | Release candidate | 1–5 | Run all A01–A18, evaluate performance, verify migration and clean-room restore. Publish a local build guide and explicit known gaps. |

## First vertical slice

Use one disposable folder containing a typed lease, an image of a receipt and a 90-second generated video. Start with inventory and native clause search. Emit unsupported stage warnings for unimplemented OCR and frame search. Replace each warning with measured behavior as the corresponding adapter lands. Keep the CLI examples and API contract stable across increments.

## Decisions to make with evidence

| Question | Initial choice | Revisit when |
| --- | --- | --- |
| Embedded or server database? | SQLite plus FTS5 on local storage | Multiple simultaneous writers or cross-host sharing become required |
| Native or external extraction? | Rust coordinator with isolated, replaceable workers | The worker protocol materially dominates profiling |
| Embedding model? | Compare compact CLIP and SigLIP 2 Base | Measured retrieval and throughput select a winner. Never use a model with 7B or more parameters. |
| Vector storage? | Exact search, versioned vectors and filtered candidate sets | Warm p95 exceeds budget. Compare approximate recall before adoption. |
| Sampling policy? | Five-second baseline with explicit gaps | Short-event misses justify adaptive scene sampling |
| Where does personal context belong? | Profile-local decisions and client-owned annotations | Explicitly authorized integrations need stable import or export contracts |

## First real-world pilot after synthetic tests

Start with an explicitly chosen, read-only subset. Make a source manifest, capture a baseline and verify private state location. Run one holiday query, one object query, a receipt total, a lease clause and a timestamped video search. Compare expected hits and misses with the user's chosen baseline. Report gaps before scaling. Neither this plan nor a successful synthetic run authorizes access to any personal account or library.
