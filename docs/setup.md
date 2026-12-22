# Sift 0.1 · local developer preview

Tested on Linux x86-64 with Rust 1.100.1, Python 3.12 and English Tesseract 5.3.4. The executable uses Unix APIs. For the native Apple Silicon build, see [Mac setup](mac.md). Windows and installer validation are outstanding. Use only trusted test inputs. The subprocess is a parser boundary, **not a sandbox**.

## Build

Start inside the checkout. Keep the toolchain, model store, test media and SQLite state in distinct directories outside Git. The following creates a fresh private working directory. Retain the exported paths in your shell for later runs.

```sh
umask 077
export WORK="$(mktemp -d)"
export CARGO_TARGET_DIR="$WORK/target"
export SIFT_HOME="$WORK/catalog"
export SIFT_PYTHON="$WORK/env/bin/python"
export SIFT_MODELS="$WORK/models"
python3 -m venv "$WORK/env"
"$SIFT_PYTHON" -m pip install -r requirements-test.txt
cargo build --release --locked
export PATH="$CARGO_TARGET_DIR/release:$PATH"
sift --help
sift doctor
```

Core extraction uses the Python libraries in `requirements.txt`. The Rust binary embeds the worker source at build time. The worker imports installed dependencies in isolated mode. The acceptance pack additionally needs the packages in `requirements-test.txt`, English Tesseract on PATH, and DejaVu Sans. The CLI needs no server. Status, duplicates and nonvisual queries work without the Python process.

## Optional visual retrieval

An explicit download is needed only for visual queries and embedding. The benchmark uses [Xenova's quantized CLIP ViT-B/32 conversion](https://huggingface.co/Xenova/clip-vit-base-patch32/tree/6b7c523703ae26e39be4b03774966f8571c7f523) on CPU. No weights are redistributed. Review the upstream model terms before redistribution. Each worker checks SHA-256 against `src/worker.py` before loading each file. An offline copy of the same three files works. No image, text, query or catalog is sent to the model host.

```sh
mkdir -p "$SIFT_MODELS"
base=https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/6b7c523703ae26e39be4b03774966f8571c7f523
for file in tokenizer.json onnx/text_model_quantized.onnx onnx/vision_model_quantized.onnx
do
  curl --fail --location "$base/$file" --output "$SIFT_MODELS/$(basename "$file")" || break
done
sift doctor
```

Check that `ocr` and `visual` both report true before running the complete acceptance pack. A changed model or preprocessing policy requires a fresh state directory. No generative LLM or external inference endpoint is used.

## Run the 100-file demo

```sh
"$SIFT_PYTHON" tools/fixtures.py "$WORK/samples"
sift index "$WORK/samples" --dry-run
sift index "$WORK/samples" --ocr --embed
```

**Exit 4 is expected for this set.** Check that the only five failures are under `broken/`. The rest of the catalog is usable. The generator refuses to overwrite an existing directory. It creates 40 illustrated JPEGs with synthetic EXIF, 15 short MP4s, 15 receipts, 10 legal documents, 10 controls, 5 copies and 5 damaged inputs. The receipts include eight PNGs, so a media filter can include both the 40 stills and eight receipt photos.

```sh
sift status
sift duplicates
sift search --kind receipt --text Northline
sift search --kind legal --text "automatic renewal"
sift search --media video --text "Checkpoint 100"
sift search --media photo --visual "a decorated Christmas tree" --limit 10
sift search --year 2019 --near 35,-80,1
hit="$(sift search --media video --text 'Checkpoint 100' | "$SIFT_PYTHON" -c 'import json,sys; print(json.load(sys.stdin)["hits"][0]["hit_id"])')"
sift why "$hit"
sift nearby "$hit" --seconds 8
```

Repeat the same index command after changes or interruption. Use `--verify` to rehash all files and retry cached errors. A known digest reuses existing extraction. `--source` defaults to `archive`. A source alias is bound to a root and device identity. Use different aliases for disjoint roots, and a fresh `SIFT_HOME` to change OCR, embeddings or sampling interval. The default state location without an override is `~/.local/share/plomado/sift`. Protect the directory and backups. The database holds plaintext OCR, paths, GPS and vectors.

## Local HTTP

Use an ephemeral token in a private shell. The server binds to IPv4 loopback, accepts the exact Host address, and rejects requests carrying Origin. A token permits reading the entire selected catalog. Do not proxy or expose the port.

```sh
export SIFT_TOKEN="$("$SIFT_PYTHON" -c 'import secrets; print(secrets.token_hex(32))')"
sift serve --port 7318 &
server_pid=$!
```

When the listening message appears, run a search from that same shell. The example loads the token from the environment.

```sh
"$SIFT_PYTHON" - <<'PY'
import os, urllib.request as u
request=u.Request("http://127.0.0.1:7318/v1/search",data=b'{"kind":"receipt","limit":1}',
                  headers={"Authorization":"Bearer "+os.environ["SIFT_TOKEN"],"Content-Type":"application/json"})
print(u.urlopen(request,timeout=15).read().decode())
PY
kill "$server_pid"
unset SIFT_TOKEN
```

The four authenticated routes in [OpenAPI](../contracts/openapi.json) use the same Rust query implementation as the CLI. Search is a read operation. All results are JSON, including without `--json`. Access is local to the account and machine. No background service is installed.

## Verify independently

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked --release
"$SIFT_PYTHON" tests/accept.py "$CARGO_TARGET_DIR/release/sift"
```

The integration test creates and removes its own temporary workspace. Run with normal Python assertions enabled. It exercises both interfaces, verifies source hashes, kills a separate test scan in its own process group and checks recovery. It does not need a personal library. Timing includes local requests and worker startup where applicable.
