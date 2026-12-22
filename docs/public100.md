# Public evaluation · Apple Silicon

**100 distinct files indexed.** [Native build, tests and job logs](https://github.com/plomado/sift/actions/runs/50955955310) · [tested source](https://github.com/plomado/sift/commit/e06c98e593271f8c4417b7e262f011319cdce42b) · [Mac setup](mac.md)

The hosted runner reported Darwin arm64 and macOS 15.8.3. Cargo release and five Rust tests passed, the executable was identified as Mach-O arm64 and `codesign --verify` passed. This was a hosted test. No personal collection was used. The executable has no Developer ID signature or notarization.

## Workload and results

The [manifest](../tools/public100.json) pins URLs and SHA-256 hashes. The [benchmark](../tools/public100.py) verifies input integrity before and after the test. Twenty additional receipt answer keys stay outside the indexed directory. No raw test inputs, answer files, extracted text, catalogs or model weights are tracked in Git.

| Metric | macOS arm64 | Forge Linux x86-64 |
| --- | ---: | ---: |
| Initial index, OCR and embeddings enabled | 33.405 s | 46.198 s |
| Repeat with all 100 unchanged | 12 ms | 114 ms |
| Indexed / attempted | 100/100 | 100/100 |
| Expected image first | 34/50 | 34/50 |
| Expected image in top five | 46/50 | 45/50 |
| Receipt scans labeled receipt | 20/20 | 20/20 |
| Other files also labeled receipt | 1/80 | 1/80 |
| Receipts with a total candidate | 17/20 | 17/20 |
| Receipts with exactly one distinct candidate amount matching the key | 11/20 | 11/20 |
| Contracts with at least one page labeled legal | 15/15 | 15/15 |
| Other files also labeled legal | 1/85 | 1/85 |
| Videos indexed / videos with a nonzero sample timestamp | 5 / 3 | 5 / 3 |

Single runs with local storage. Timings are internal index elapsed times, excluding downloads, provisioning, separate query tests and input hash verification by the harness. No extrapolation to a personal Mac or large NAS. A five-second stride may capture only the initial frame in a short clip. The video checks verify extraction, not scene accuracy.

The 50 [ImageNet sample images](https://github.com/EliSchwartz/imagenet-sample-images) each have a class label. The test asks for a photo of that class and checks the rank of the expected file across image media, including receipt scans. It does not measure every object in an image. Five existing video samples come from [OpenCV](https://github.com/opencv/opencv) and [OpenCV extra](https://github.com/opencv/opencv_extra). The other inputs are 20 [SROIE receipt scans](https://github.com/zzzDavid/ICDAR-2019-SROIE), 15 [CUAD contracts](https://huggingface.co/datasets/theatticusproject/cuad), and 10 [RFC documents](https://www.rfc-editor.org/). The source projects retain their own usage terms.

## Interpretation

On the initial Forge run, extract-1 found 7/20 receipt scans, labeled six other files as receipts and extracted zero matching totals. It found all 15 contracts with one additional legal hit. We inspected receipt OCR and revised the transaction cues, row layout pass and total rules. The revised worker uses extract-2. Use a fresh state directory. Reusing extract-1 observations would mix rule versions.

These are development-set results. Both the retest and native Mac run use the same files that informed the changes. They do not establish holdout accuracy. Review every monetary candidate against the source. The benchmark compares amounts only, without validating currency or accounting treatment.

The private pilot helper was exercised on the public sample folder on Forge. That run verified unchanged source bytes and emitted aggregate counts only. It has not run against the user's files.

## Artifact identity

The GitHub artifact contains `sift-macos-arm64.tar.gz`. SHA-256 of the inner tarball is `f6100239d3d97fab4b038860de19dad5a6dabc6581077b0fedcc6439c40c2d2b`. SHA-256 of the executable is `24c6bb0ae10e8f8f56726f3a95c36cfc26c119158ed46b9637095b20f80ec95e`. The direct handoff ZIP expands these same files into a Sift folder.
