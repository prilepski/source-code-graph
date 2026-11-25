# The configuration file

One JSON file tells `legacy-graph` which repositories to read, which adapters to run and where to write. It is plain JSON (no comments, no trailing commas; a UTF-8
byte-order mark is accepted). Check a file without building anything:

```
legacy-graph validate-config --config config.json
```

It prints `configuration OK: N repositories, output <dir>` and exits 0, or prints **every** problem it found, one per line, each prefixed by its JSON path, and exits 2.
Unknown keys are errors (a misspelt key is never silently ignored).

## Example

[examples/config.example.json](examples/config.example.json) is a complete file; [examples/config.annotated.jsonc](examples/config.annotated.jsonc) is the same file with a comment on every key
(comments are for reading only: remove them before using it). A minimal one:

```json
{
  "version": 1,
  "output": {"dir": "graph-output"},
  "repositories": [{"name": "aqs", "path": "/work/aqs"}],
  "adapters": [{"builtin": "project-build"}, {"builtin": "tsql"}]
}
```

Paths (`output.dir`, `repositories[].path`) are absolute, or relative to the folder that holds the configuration file; `~` and `${ENV}` / `$ENV` are expanded.

## Reference

Every key the loader accepts. Keys are written as a path: `repositories[].name` is the `name` of each entry of `repositories`.

### Top level

| Key | Required | Default | Meaning |
|---|---|---|---|
| `version` | yes | | Must be `1`. |
| `comment` | no | | Free text for the humans who maintain the file. Ignored. |
| `output` | yes | | Where results go (below). |
| `repositories` | yes | | A non-empty list of the repositories to index (below). |
| `adapters` | no | `[]` | The adapters to run, in order. With none, only the file classification graph is built. |
| `classification` | no | | Your own vendor, generated and demo rules, and files to ignore. |
| `llm` | no | off | The cross-solution linker. No model is called unless a real provider, `live`, both spending caps and a key are all set. See [llm.md](llm.md). |

### `output`

| Key | Required | Default | Meaning |
|---|---|---|---|
| `output.dir` | yes | | The output directory. It must be empty, or created by this tool (it holds a `.codegraph-output` marker); anything else is refused. It may lie inside a repository (the classifier never indexes it); a repository may **not** lie inside it. Everything the tool writes goes here and nowhere else. |
| `output.include_snippets` | no | `true` | `true`: edge evidence keeps the source line. `false`: only file and line are stored; use it when the output goes to readers who cannot see the source repositories. |
| `output.keep_intermediate` | no | `false` | `true`: keep `work/` (the adapters' intermediate JSONL and logs) after a successful build; `legacy-graph build --keep-intermediate` does the same for one run. `work/cache` is always kept. |

### `repositories[]`

| Key | Required | Default | Meaning |
|---|---|---|---|
| `repositories[].name` | yes | | Lowercase letters, digits, `_` and `-`, starting with a letter or digit; unique. It prefixes every path-based node id (`file:aqs/src/Orders.cs`). |
| `repositories[].path` | yes | | An existing directory; two repositories may not be the same directory. It is only ever read. |
| `repositories[].ref` | no | | A label recorded in `manifest.json` (a branch or tag name). The tool does not check anything out: what is on disk is what is read. The commit (`git rev-parse HEAD`) is recorded when `git` is installed and the folder is a repository. |
| `repositories[].scopes` | no | `["all"]` | A non-empty list of strings; handed to adapters you write yourself as `{scope}` (comma separated). The built-in adapters do not use it. |

### `adapters[]`

An adapter is a program that reads one repository and writes `nodes.jsonl` and `edges.jsonl` (and optionally `errors.jsonl`, `unresolved.jsonl`) into the folder it is given; a
non-zero exit code fails the build. Give either `builtin` or `command`.

| Key | Required | Default | Meaning |
|---|---|---|---|
| `adapters[].builtin` | one of the two | | A built-in adapter: `project-build`, `tsql`, `xml`, `codegraph`, `vb6-asp`, `web`, `generators` or `pipeline`. It runs as `python -I -m legacy_graph.adapters.<name>` (the repository being read cannot shadow a Python module). The name defaults to the adapter's. |
| `adapters[].command` | one of the two | | Your own adapter: a non-empty list of strings, never a shell string. Placeholders: `{repo_name}`, `{repo_path}`, `{out_dir}`, `{work_dir}`, `{scope}`. Any other placeholder is an error. |
| `adapters[].name` | for `command` | the builtin's name | Lowercase letters, digits, `_`, `-`; unique. |
| `adapters[].timeout_seconds` | no | `3600` | A positive integer; the adapter is killed and the build fails when it takes longer, on one repository. |
| `adapters[].repos` | no | all | A list of repository names to run on. |

Order matters: list `project-build` first (the others use its file membership and project data), `tsql` before anything that links SQL names, and leave `codegraph` after
`project-build`. The adapters, what they read and what they leave in `unresolved` are in the [README](../README.md#use) and [coverage-and-unresolved.md](coverage-and-unresolved.md).

### `classification`

| Key | Required | Default | Meaning |
|---|---|---|---|
| `classification.rules[]` | no | `[]` | Your rules; they are checked first and win over the built-in ones (vendor directories such as `node_modules`, `*.min.js`, generated-code headers, `samples/` ...). |
| `classification.rules[].origin` | yes | | `first-party`, `vendor`, `generated` or `demo`. |
| `classification.rules[].path_glob` | yes | | A glob on the repository-relative path with forward slashes, ignoring case; `*` also matches `/`, so `legacy/lib/*` covers everything below `legacy/lib`. |
| `classification.rules[].reason` | no | `config rule <glob>` | Stored per file and shown in the classification review page. |
| `classification.ignore_globs` | no | `[]` | A list of globs (same matching); a matching file is not walked at all: no File node, and the built-in adapters never see it. |

Vendor code is classified, not discarded: queries hide it by default (`include_vendor` false), and the `codegraph`, `web`, `generators` and `pipeline` adapters do not read vendor files. Every build writes a review page for each repository
(`reports/classification-review-<name>.md`): the rules are generic, and only the people who own the code can say whether they fit.

### `llm`

Off by default and not needed to build. All keys are optional; the section and its keys are explained, with the safety limits and the live gate, in [llm.md](llm.md). **A real model call needs `llm.provider` set to a real provider AND `llm.live: true` AND both `llm.max_calls` and `llm.max_output_tokens_total` AND the key in the environment variable.** Every default below is the fail-closed one: with the defaults nothing connects anywhere.

| Key | Default | Meaning |
|---|---|---|
| `llm.enabled` | `false` | `true`: a build replays stored verdicts and reviewer decisions as `LIKELY_*` edges. It never calls a model. |
| `llm.provider` | `none` | `none` (refuses to run), `mock`, `replay`, or a real provider: `claude` (Anthropic Messages API), `copilot` (GitHub Models, see the retirement note in [llm.md](llm.md#providers)), `openai-compatible` (any endpoint with an OpenAI-style chat completions route, reached by `base_url`), `anthropic-compatible` (the same for the Messages route). |
| `llm.model` | `mock-adjudicator-1` | The model label of `mock` and `replay`. A real provider's model is not set here: it comes from `llm.model_selection`. |
| `llm.base_url` | none | Required for `openai-compatible` and `anthropic-compatible`; optional for `claude` and `copilot`. `https://`, or `http://` only for `localhost` or a loopback address. No credentials, query or fragment in it. |
| `llm.org` | none | `copilot` only: bill an organisation (path `/orgs/NAME/inference`); cannot be combined with `base_url`. |
| `llm.api_key_env` | none | The environment variable that holds the key. Default per provider: `ANTHROPIC_API_KEY` (`claude`), `GITHUB_TOKEN` (`copilot`), `LLM_API_KEY` (the two compatible ones). The key is read from the environment only and written nowhere. |
| `llm.live` | `false` | Must be `true` for a real call. Needs both caps below, or the configuration is refused. |
| `llm.max_calls` | `none` | Hard cap on HTTP calls of a run, retries and model-choice calls included. Required with `live`. |
| `llm.max_output_tokens_total` | `none` | Hard cap on output tokens of a run. Each call reserves `max_output_tokens` before it is sent, so the cap is never exceeded. Required with `live`. |
| `llm.max_output_tokens` | `512` | Output limit of one call (16 to 32000). |
| `llm.concurrency` | `1` | Requests in flight at once (1 to 8). |
| `llm.timeout_seconds` | `60` | Timeout of one request (1 to 600). |
| `llm.max_retries` | `3` | Retries of a 429, a 5xx or a network failure, with exponential backoff that honours `Retry-After` (0 to 10). |
| `llm.model_selection` | `auto` | `auto`: a selector model chooses the model for the task once, and the choice is recorded and replayed. `pinned`: the models file names it. See [llm.md](llm.md#choosing-the-model). |
| `llm.models_file` | `none` | The models file ([examples/llm-models.json](examples/llm-models.json)). Default: `llm-models.json` next to the configuration file. |
| `llm.threshold_model` | `none` | The model `llm.threshold` was calibrated for. When set, a pick by any other model is not accepted by the threshold (queue bucket `uncalibrated`). |
| `llm.cassette` | none | For `replay`: recorded responses (a path inside `output.dir`, or absolute). |
| `llm.record` | `false` | Append every response to `llm/cassettes/recorded.jsonl` (also on top of a real provider). |
| `llm.threshold` | `0.9` | Verdicts at or above become edges; below goes to the review queue. A placeholder until calibrated on a human-labelled set, for one model (`llm.threshold_model`). |
| `llm.approved_confidence` | `0.85` | The confidence stored on an edge a reviewer approved. |
| `llm.max_candidates` | `5` | Bound on the candidate list per reference (1 to 20). |
| `llm.fuzzy_threshold` | `0.85` | Minimum similarity of a fuzzy name match (0.5 to 1). |
| `llm.include_snippets` | `false` | A bounded, redacted source snippet is part of the request; also needs `output.include_snippets`. Off by default: with real providers it decides whether source text leaves the machine. |
| `llm.snippet_context_lines` | `2` | Lines of context each side of the reference (0 to 10). |
| `llm.snippet_max_chars` | `600` | Snippet size bound (50 to 4000). |
| `llm.include_vendor` | `false` | Vendor code is a source of references and a possible target. |
| `llm.min_name_length` | `5` | Shorter normalised names are low-specificity (1 to 30). |
| `llm.low_specificity_names` | `[]` | Extra names (case-insensitive) that need corroboration. |
| `llm.common_name_solutions` | `3` | A name defined in this many other solutions is low-specificity (2 to 100). |

## What the loader refuses

Each message below is printed with its JSON path (`$.output.dir: ...`) by `validate-config` and `build`; the fixes are in [troubleshooting.md](troubleshooting.md#configuration-errors-exit-code-2).
A repository inside the output directory, a repository path that is not a directory, a duplicate name, an unknown adapter, an unknown placeholder, a `builtin` given together
with a `command`, an `llm.provider` that is not one of the seven listed above, `llm.live` without both spending caps, a plain `http://` `llm.base_url` that is not loopback.
