"""Build one native, version-checked archive and unpack it for testing (Python 3.12)."""
import argparse
import hashlib
import platform
import re
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {("Darwin", "arm64"): "macos-arm64", ("Linux", "x86_64"): "linux-x86_64"}
FILES = (
    "INSTALL.md", "requirements.txt", "tools/public100.py", "tools/public100.json",
    "tools/personal100.py",
)


def release_tag(version, heading, requested):
    tag = f"v{version}"
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("Expected a numeric major.minor.patch version")
    if heading != f"# Sift {tag}":
        raise ValueError(f"Start RELEASE.md with '# Sift {tag}'")
    if requested and requested != tag:
        raise ValueError(f"Publish input must match {tag} exactly")
    return tag


def package(binary, work, requested):
    import tomllib

    manifest = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]
    heading = (ROOT / "RELEASE.md").read_text().splitlines()[0]
    tag = release_tag(manifest["version"], heading, requested)
    target = TARGETS[platform.system(), platform.machine()]
    name = f"sift-{tag}-{target}"
    if work == ROOT or ROOT in work.parents:
        raise ValueError("Use a fresh work directory outside the checkout")
    dist = work / "dist"
    dist.mkdir(parents=True)
    archive = dist / f"{name}.tar.gz"
    files = FILES
    if target == "macos-arm64":
        files += ("tools/setup-mac.sh", "docs/mac.md")
    with tarfile.open(archive, "x:gz") as tar:
        for path in ("sift", *files):
            source = binary if path == "sift" else ROOT / path
            if source.is_symlink() or not source.is_file():
                raise ValueError(f"Expected regular file for {path}")
            tar.add(source, arcname=f"{name}/{path}", recursive=False)
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(work, filter="data")
    cli = work / name / "sift"
    version = subprocess.check_output([cli, "--version"], text=True).strip()
    if version != f'{manifest["name"]} {manifest["version"]}':
        raise ValueError(f"Unexpected executable version: {version}")
    subprocess.run([cli, "--help"], check=True, stdout=subprocess.DEVNULL)
    if target == "macos-arm64":
        subprocess.run(["codesign", "--verify", cli], check=True)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (dist / f"{name}.sha256").write_text(f"{digest}  {archive.name}\n")
    print(work / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--publish-tag", default="")
    args = parser.parse_args()
    package(args.binary, args.work.resolve(), args.publish_tag)
