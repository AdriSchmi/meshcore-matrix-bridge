# Contributing

Keep tests independent of real devices and accounts. Use reserved example domains, randomly generated test credentials and the TCP double in `tests/companion.py`. Do not send live radio traffic as a test. Keep user-specific settings, radio identity and state outside this checkout.

## Reproduce the checks

```sh
docker compose config --quiet
docker build --target verify -t local/meshcore-verify .
docker run --rm --init --network none --read-only --cap-drop ALL \
  --tmpfs /tmp:rw,nosuid,nodev,size=384m,mode=1777 local/meshcore-verify
docker build --target release -t local/meshcore-bridge .
docker run --rm --network none --read-only local/meshcore-bridge --version
```

The build needs network access to public dependencies. Tests run without external network access. The integration suite provisions a disposable loopback Synapse, creates new local accounts, exercises encrypted room traffic in both directions against a simulated Companion, checks pause/restart and tests sender permissions. It also checks the receive-only bot path without an appservice. Do not run that test against an existing server. A passing test is not a hardware compatibility claim.

For rapid local iteration with Python 3.13, use an empty virtual environment. Install `build.lock` with `pip install --require-hashes -r build.lock`, then install `requirements.lock` with `pip install --require-hashes --no-build-isolation -r requirements.lock`. Install `quality.lock` for lint. Run `ruff check .`, `ruff format --check .` and `python -m unittest discover -s tests`. For `python -m tests.integration`, set `SYNAPSE_PYTHON` to the **absolute** Python path of a separate disposable environment with `matrix-synapse==1.167.1` installed.

## Review checklist

1. Add a failing regression test for behavior changes. Exercise both sender modes. Keep the default receive-only. Confirm that old or unauthorized messages, commands and ambiguous contacts cannot trigger a radio send.
2. For dependency updates, start with `requirements.in`. Resolve a fresh Python 3.13 lock with hashes (for example `uv pip compile --python-version 3.13 --generate-hashes requirements.in -o requirements.lock`). Review every changed package, wheel hash and source build. CI requires compatible Linux wheels on amd64 and arm64; only `atomicwrites` is allowed to build from source. Update the build and quality locks independently. Never insert an authenticated index URL.
3. Run Gitleaks on staged files and history with redaction, inspect the diff and check the Docker context. Do not attach private captures to issues. See [SECURITY.md](SECURITY.md).
4. Keep pull requests focused and document any migration or permissions change. This project's code is MIT-licensed. Third-party dependencies retain their own licenses.

## Maintainers: releases

Review a green `main` commit. Update the CLI version, Compose default, install examples and changelog together. Push the exact release commit as a `vMAJOR.MINOR.PATCH` tag. Manual runs, branches and pull requests only test and build. Only matching tag pushes can upload artifacts and run the publishing job. It uses GitHub's short-lived workflow token; no persistent registry password is required.

The two native Linux jobs build the release image from the same application stage as the isolated tests. The release job loads the resulting archives, checks architecture and revision, publishes both variants plus a multi-architecture index on GHCR, and attaches the archives, checksums and manifest to a GitHub Release. Verify anonymous pulls: GHCR package visibility is separate from repository visibility. On a new package choose **Package settings → Change visibility → Public** if required. The GitHub Release archives remain accessible independently. Do not replace a published tag to fix a release; cut a patch instead.
