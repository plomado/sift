# Sift releases

## Verify a download

On [GitHub Releases](https://github.com/plomado/sift/releases), select the prerelease you want. Download `SHA256SUMS` and **one** matching archive from the same release into a fresh folder. The automatic source archives require a compiler. These commands use v0.1.0 as an example. Substitute the tag you selected.

```sh
tag=v0.1.0
# On Apple Silicon
archive="sift-$tag-macos-arm64.tar.gz"
# On Linux x86-64 use this instead
# archive="sift-$tag-linux-x86_64.tar.gz"
awk -v name="$archive" '$2 == name' SHA256SUMS | shasum -a 256 -c -
```

Expect the exact filename followed by `OK`. On Linux you can replace `shasum -a 256` with `sha256sum`. Stop if anything differs. Check the selected version and download both files again. A checksum detects damaged or mismatched files. It does not authenticate the publisher.

```sh
tar -xzf "$archive"
cd "${archive%.tar.gz}"
./sift --version
```

Expect `plomado-sift 0.1.0` for this example. Follow `INSTALL.md` in that folder for Python 3.12, Tesseract and optional model setup. Mac builds are ad hoc signed and unnotarized. Keep the old executable and catalog together for rollback.

## Prepare a preview

A maintainer with repository write access can run [Sift release](https://github.com/plomado/sift/actions/workflows/release.yml) from **Actions → Run workflow**. Use `main`. No extra secrets or local signing credentials are required.

1. Pick an unused version. Update `Cargo.toml`, run `CARGO_TARGET_DIR="$(mktemp -d)" cargo check` to refresh `Cargo.lock`, and review the diff. Update `RELEASE.md` with the matching `# Sift vX.Y.Z` heading, user-visible changes, known limits and upgrade or reindex steps. For the initial preview the version is already set.
2. Push the reviewed changes to main. Changes to the release notes, packager or release workflow on main or `macos/real-100` rehearse automatically. To repeat manually, leave **publish_tag** blank. Both runners download dependencies, verified public fixtures and model weights. Expect the build and verification jobs to pass and publication to be skipped. Unzip the **sift-release** artifact and verify the downloads above.
3. Review the [release criteria](acceptance.md), open gaps and [regression evidence](../AGENTS.md) for the exact commit. To publish, run the same workflow on main with **publish_tag** set to the exact version, for example `v0.1.0`. This rebuilds and retests, creates the tag on the tested main commit and publishes a GitHub **prerelease**. Check the tag, notes and three assets on GitHub, then repeat the download check. Never reuse a published version.

Both platforms run the Rust tests with the lockfile, check the extracted executable and index the 100 public files twice. The second pass must find all 100 unchanged. These checks do not certify retrieval accuracy or production readiness. Each run records the source commit and verification link in the notes. Only a manual publication job receives repository write access.

## If a run fails

- Before tag creation, fix the failure and repeat. A moved main branch needs a new run. An existing tag blocks creation.
- If a tag was created but publication failed, check GitHub for a partial draft. Match the tag to the run commit and verify the **sift-release** files from that exact run. Complete the draft manually with those files or retire the version. Do not move a tag or swap published assets.
- If a published build is faulty, warn users in the notes and issue a new patch version. Restore the previous executable and its original catalog. Preserve the failed catalog separately.
