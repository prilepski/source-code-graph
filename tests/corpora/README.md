# Open-source test corpora

One open-source repository per technology, used as read-only test input for robustness, coverage and performance
checks (design doc section 10). Nothing from these repositories is ever committed here.

| File | Purpose |
|---|---|
| `corpora.json` | One entry per technology: pinned repo (commit SHA), declared license, sparse-checkout scope, file types, minimum expected file counts, notes. `repo: null` means fixtures only. |
| `license_gate.py` | License gate (library and CLI). Decides `allowed`, `dropped` or `no-repo` per technology. |
| `test_license_gate.py` | Offline tests of the gate, a static check of `corpora.json`, and one live test per technology. |
| `../conftest.py` | Runs the gate before the first test marked `corpus`; skips tests whose corpus was dropped and prints a summary. |

## Running

```
pip install -r ../tsql-eval/requirements.txt pytest   # pytest only needed for the tests
python license_gate.py            # print verdicts (add --strict to exit 1 if anything is dropped)
cd .. && pytest                   # gate unit tests + live gate wiring
pytest --corpora-offline          # cached license text only; no network
python license_gate.py --refresh  # ignore the cache and re-download license text
```

## License policy

Allowed (default, set in `corpora.json`): MIT, BSD-2-Clause, BSD-3-Clause, Apache-2.0, ISC, Unlicense, CC0-1.0, Zlib.

A corpus is **dropped** (fail closed) when any of these holds:

- the `ref` is not a pinned 40-hex commit SHA;
- no license file exists at the pinned commit (all rights reserved by default);
- a license file (repository root or any listed subpath) is not recognised, or is copyleft or otherwise outside the allowlist (GPL, LGPL, AGPL, MPL, EPL, ...);
- the detected license differs from the one declared in `corpora.json`;
- the license text cannot be verified (network down and no cached text);
- the host is not github.com.

Cache: license text is cached per (repo, commit, subpaths) in `.cache/licenses/`. A commit SHA is immutable, so the cache never
goes stale; the policy is re-applied to the cached text on every run.

## Adding or changing a corpus

1. Find the repo; resolve a SHA with `git ls-remote <url> HEAD`.
2. Add or edit the entry in `corpora.json` (`ref`, `license`, `subpaths`, `include`, `expected_min_files`).
3. Run `python license_gate.py --strict`. If the entry is dropped, pick another repo.
4. Bumping a `ref` re-runs the license check automatically.

## Limits (read before relying on it)

- The gate reads the license files at the repository root and in each listed subpath. It does not scan per-file headers or
  third-party code bundled inside a repository (for example, scripts vendored in Dnn.Platform). That is acceptable only because
  corpora are read-only inputs: never copy their content, snippets or generated edges into committed fixtures, reports or docs.
- Detection is a text-signature heuristic; unknown text is dropped, never guessed. It is not legal advice.
- The gate checks the license of the corpus, not whether your organisation allows analysing code under a given license.

## Planned next: fetcher (not implemented yet)

`fetch.py`, which only accepts `allowed` verdicts:

1. `git clone --depth 1 --filter=blob:none --no-checkout <url>` into `.cache/repos/<owner>__<repo>__<sha>` (one clone shared by all technologies that use the repo).
2. `git sparse-checkout` for `subpaths` and `include` globs; check out exactly the pinned `ref`.
3. Verify the checked-out file counts against `expected_min_files` (guards against a wrong scope or a truncated fetch).
4. Expose the path through a `corpus_path` fixture; never execute anything from the corpus.
5. Then the coverage runner: run each adapter on its corpus and record files seen / parsed / failed, fallback rate and runtime.
