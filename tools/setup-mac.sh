#!/bin/bash
# Run explicitly from a trusted Sift release or source checkout on Apple Silicon.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
if [ "$(uname -sm)" != "Darwin arm64" ]; then echo 'Requires a native Apple Silicon terminal.' >&2; exit 2; fi
python="${PYTHON312:-python3.12}"
command -v "$python" >/dev/null && command -v tesseract >/dev/null || {
  echo 'Install Python 3.12 and English Tesseract first (brew install python@3.12 tesseract).' >&2
  exit 3
}
root="${SIFT_RUNTIME:-$HOME/Library/Application Support/Plomado/Sift/0.1-2}"
"$python" - "$root" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1]).expanduser().resolve()
if not p.is_absolute() or not Path(sys.argv[1]).is_absolute() or p==Path.cwd() or Path.cwd() in p.parents or p in Path.cwd().parents:
    raise SystemExit('Choose an absolute runtime path separate from the checkout')
if sys.version_info[:2]!=(3,12):raise SystemExit('Python 3.12 required')
p.mkdir(mode=0o700,parents=True,exist_ok=True)
if p.stat().st_mode & 0o077:raise SystemExit('Use an owner-only directory')
PY
if [ ! -x "$root/env/bin/python" ]; then "$python" -m venv "$root/env"; fi
"$root/env/bin/python" -m pip install --only-binary=:all: -r requirements.txt
"$root/env/bin/python" -B - "$root/models" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0,str(Path('tools').resolve()))
from public100 import models
models(Path(sys.argv[1]),True)
PY
if [ -x ./sift ]; then
  cli="$PWD/sift"
else
  export CARGO_TARGET_DIR="$root/target"
  cargo build --release --locked
  cli="$CARGO_TARGET_DIR/release/sift"
fi
codesign --verify "$cli"
SIFT_PYTHON="$root/env/bin/python" SIFT_MODELS="$root/models" "$cli" doctor
printf 'Ready. In this shell run\nexport SIFT_PYTHON=%q SIFT_MODELS=%q SIFT_HOME=%q\n' "$root/env/bin/python" "$root/models" "$root/catalog"
printf '%q --help\n' "$cli"
