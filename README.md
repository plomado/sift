# Sift

**Find the right file, page, or second of footage.** Sift is a local developer preview for photos, video, and documents. Its first client is a command-line tool. A read-only HTTP API exposes the same queries to other applications.

**0.1 · Apple Silicon and Linux developer preview.** [Mac setup and private test](docs/mac.md) · [100 public files on macOS](docs/public100.md) · [Build and run the synthetic demo](docs/setup.md) · [Measured results and limitations](docs/verification.md). The Rust CLI embeds a Python worker for local media extraction and compact visual encoding. Use trusted inputs only. Examples assume an initialized environment.

[GitHub Releases](https://github.com/plomado/sift/releases) · [Verify a download](docs/releases.md#verify-a-download) · [Prepare a preview](docs/releases.md#prepare-a-preview)

Until the first prerelease appears, use the source setup above. A successful Actions rehearsal does not publish a release.

```sh
sift index --source archive --root "$WORK/samples" --ocr --embed
sift search --visual "Christmas morning" --year 2019
sift search --media video --visual "opening presents"
sift search --kind receipt --text "Northline" --json
sift search --kind legal --text "automatic renewal"
sift duplicates
sift status
```

A receipt photographed on a phone is both a photo and a receipt. A scan of a lease can match the clause on page seven. A family movie can match at 80 seconds. Sift should keep those distinctions visible in every result.

## Read in this order

| Document | Decision it supports |
| --- | --- |
| [Intent](docs/INTENT.md) | The standing purpose: a file-agnostic index keyed on content and meaning, not paths |
| [Product requirements](docs/requirements.md) | What to ship and what to defer |
| [Architecture](docs/architecture.md) | Component boundaries, runtime layout and scaling |
| [Data model and lifecycle](docs/data.md) | Identity, evidence, corrections, replay and removal |
| [Extraction and ranking](docs/retrieval.md) | How to interpret pixels, text, dates and locations |
| [CLI and HTTP](docs/interface.md) · [OpenAPI](contracts/openapi.json) | How programs use Sift |
| [Verification plan](docs/acceptance.md) | Reproducible scenarios and performance gates |
| [Build sequence](docs/roadmap.md) | Reviewable increments, dependencies and release decisions |
| [Contributor boundaries](AGENTS.md) | What may enter this repository |

## Operating principles

1. Open originals read-only. Keep the catalog, model weights, private settings, caches, logs and exports outside the checkout.
2. Use metadata, OCR, compact encoders and explicit rules. No generative model or hosted inference is needed. Models with 7 billion parameters or more are excluded.
3. Return evidence with each hit. A guessed event, suggested document class and measured GPS coordinate mean different things.
4. Index incrementally. Search existing records while another batch runs. A disconnected drive should leave a searchable catalog with honest availability indicators.
5. Treat a future GUI, MCP adapter, or film editor as a client. Keep their business rules outside the index.

The first evaluation used generated media in disposable directories on Simular Forge. No personal collection is required to develop or test Sift.
