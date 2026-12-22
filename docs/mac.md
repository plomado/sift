# Sift on Apple Silicon

macOS 14+ on Apple Silicon, Python 3.12 and English Tesseract. The arm64 executable embeds the extraction code. It uses a separate Python environment and local quantized CLIP files for indexing and visual search. It is a developer build with a local code signature. It has no Apple Developer ID or notarization. Follow macOS security prompts. You can build from source using Rust instead of downloading a binary.

## First run

For a prerelease, verify the `sift-vX.Y.Z-macos-arm64.tar.gz` download against `SHA256SUMS` before extracting. Open the extracted folder containing `sift`. For a source build, clone the repository and use a current Rust toolchain. Run the following from that folder. The setup script downloads Python wheels and three digest-checked model files. It does not access any photo library. Install missing prerequisites first, e.g. `brew install python@3.12 tesseract` if you use Homebrew.

```sh
bash tools/setup-mac.sh
runtime="$HOME/Library/Application Support/Plomado/Sift/0.1-2"
export SIFT_PYTHON="$runtime/env/bin/python"
export SIFT_MODELS="$runtime/models"
export SIFT_HOME="$runtime/catalog"
cli="$PWD/sift"
if [ ! -x "$cli" ]; then cli="$runtime/target/release/sift"; fi
"$cli" doctor
```

Expect true for worker, ocr and visual. The setup and test files are outside the original media directories. Use a new catalog for the extract-2 policy. An existing extract-1 catalog is not migrated.

## Public test

```sh
"$SIFT_PYTHON" tools/public100.py "$cli" "$runtime/public100" --fetch
```

Only this opt-in command downloads the 100 public inputs and 20 answer keys. Files are verified against the manifest. Remove `--fetch` to reuse cached files offline. Its temporary catalog is discarded. Test data stays under `public100`. Results include aggregate counts, timing and visual top-k hits.

## Private pilot

Use an explicit directory of 100 trusted local files. Keep the originals outside the checkout and runtime. Never point this preview at a live Photos library bundle. Check the dry-run counts before indexing. No API service or internet connection is required once dependencies and models are installed.

```sh
"$SIFT_PYTHON" tools/personal100.py "$cli" "/absolute/path/to/selected-folder"
```

The pilot stops before indexing if the folder has anything other than 100 supported files, nested links or unsupported non-hidden files. It prints aggregate results, verifies hashes, and uses a fresh temporary local catalog that is discarded on exit. To retain a catalog instead, run `"$cli" index "/absolute/path/to/selected-folder" --ocr --embed`. A persistent catalog contains private plaintext OCR, GPS, filenames and embeddings. Keep it on a protected local disk.
