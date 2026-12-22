# Run the Sift developer preview

Start inside the extracted folder. Use a native Apple Silicon terminal on macOS 14+ or x86-64 Linux (tested on Ubuntu 24.04). The CLI runs without a server. Use trusted files only. Keep your plaintext catalog outside this folder and separate from the originals.

```sh
./sift --version
./sift --help
```

The printed version should match the archive name. Stop on a mismatch. Keep the previous folder and catalog until you have verified the new installation.

## Mac

Read `docs/mac.md` in the Mac archive. The executable has an ad hoc signature and no notarization. Setup needs Python 3.12 and English Tesseract and downloads packages and model weights. Follow macOS security prompts.

## Linux

Install Python 3.12 with venv and English Tesseract. On Ubuntu 24.04 the packages are `python3.12-venv` and `tesseract-ocr-eng` with `tesseract-ocr`. Check `python3.12 --version` and look for `eng` in `tesseract --list-langs`. From the extracted folder, create a fresh private runtime for this trial. Save the printed location to reuse it.

```sh
umask 077
runtime="$(mktemp -d "$HOME/sift.XXXXXXXX")"
echo "$runtime"
python3.12 -m venv "$runtime/env"
export SIFT_PYTHON="$runtime/env/bin/python"
export SIFT_HOME="$runtime/catalog"
export SIFT_MODELS="$runtime/models"
"$SIFT_PYTHON" -m pip install --only-binary=:all: -r requirements.txt
./sift doctor
```

Expect `worker` and `ocr` to be true. For visual search, optionally fetch three checksum-verified model files and check that `visual` becomes true.

```sh
"$SIFT_PYTHON" -B -c 'import os, pathlib, sys; sys.path.insert(0, "tools"); from public100 import models; models(pathlib.Path(os.environ["SIFT_MODELS"]), True)'
./sift doctor
```

To reopen this trial, set `runtime` to the saved path and repeat the three exports. To roll back, use your previous executable and its original runtime. Never replace the only copy of a catalog.
