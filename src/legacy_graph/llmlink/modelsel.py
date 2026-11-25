"""Which model runs a task (Phase 9b). Two modes, `llm.model_selection`:

  pinned   the models file (`llm.models_file`, default `llm-models.json` next to the configuration) maps provider -> task -> model id.
  auto     (the default) a model chooses the model:
             1. list the provider's models (optional; if the provider has no usable listing, the pinned file's ids are the catalog, and the choice record says so);
             2. send the provider's `selector` model (from the models file: no selector is a configuration error, never a guess) a task descriptor
                (task name, number of requests, p95 request size in characters, output size, strict JSON needed) and the catalog entries (id and the
                metadata the API gave, nothing invented) and ask for one id and a one-line reason. NEVER any source code or repository content;
             3. validate: the chosen id must be in the catalog; otherwise it is rejected and the pinned task model is used, or the run fails closed;
             4. record the choice in `<output.dir>/llm/model-choice.json` and REPLAY it on every later run: a build never re-chooses.
                `legacy-graph llm choose-model --refresh` does.

The chosen id is the `model` stored on every verdict, decision and edge and part of every cache key, exactly as a pinned name is.
"""
from __future__ import annotations

import datetime
import json
import math
from dataclasses import dataclass
from pathlib import Path

from .adjudicate import AdjudicatorError, BudgetExhausted, FatalProviderError, RequestNotAllowed, build_request
from .model import atomic_write_bytes, canonical, sha
from .providers import Session, catalog_hash
from .settings import COPILOT_REMOVED, REAL_PROVIDERS, LlmCfg, llm_dir

TASKS = ("adjudicate",)                                   # room for more: add the name here and a prompt that needs a model
SELECTION_PROMPT_VERSION = "model-select-1"
SELECTION_SCHEMA = "legacy-graph.llm-model-selection/1"
PLACEHOLDER_PREFIX = "REPLACE_WITH_"
MODELS_FILE_DEFAULT = "llm-models.json"
CHOICE_FILE = "model-choice.json"
MAX_REASON_CHARS = 300
SELECT_MAX_OUTPUT_TOKENS = 200

SELECT_INSTRUCTIONS = (
    "Choose the model that should run the task described under 'task', from the models listed under 'catalog' (each entry has an id and the metadata "
    "the provider published). The task needs a model that answers with one strict JSON object and has enough context for the request size and enough "
    "output for the output size. Prefer the smallest model that fits; do not guess facts that are not in the catalog. Answer with one JSON object "
    "with exactly the keys model (one of the ids in 'choices') and reason (one line), and nothing else.")


class ModelSelectionError(AdjudicatorError):
    """A configuration problem of the model choice (models file, selector, no usable model). Nothing was sent when it is raised before the selection call."""


# ---------------------------------------------------------------------------------------------------------- the models file
@dataclass(frozen=True)
class ProviderModels:
    selector: str | None
    tasks: dict[str, str]


@dataclass(frozen=True)
class ModelsFile:
    path: Path
    providers: dict[str, ProviderModels]


def models_file_path(cfg: LlmCfg, config_path: Path) -> Path:
    p = Path(cfg.models_file or MODELS_FILE_DEFAULT)
    return p if p.is_absolute() else Path(config_path).parent / p


def load_models_file(path: Path, allow_placeholders: bool = False) -> ModelsFile:
    """Strict: unknown keys, an empty id, an unknown provider or task and (unless `allow_placeholders`) a `REPLACE_WITH_...` placeholder are errors.
    Every problem is reported at once."""
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ModelSelectionError(f"models file not found: {path}; create it from docs/examples/llm-models.json or set llm.models_file") from None
    except ValueError as e:
        raise ModelSelectionError(f"models file {path} is not valid JSON: {e}") from None
    errs: list[str] = []

    def unknown(obj: dict, allowed: set[str], where: str) -> None:
        for k in sorted(set(obj) - allowed):
            errs.append(f"{where}: unknown key '{k}' (allowed: {sorted(allowed)})")

    def model_id(v, where: str) -> str | None:
        if not isinstance(v, str) or not v.strip():
            errs.append(f"{where}: must be a non-empty model id")
            return None
        if v.startswith(PLACEHOLDER_PREFIX) and not allow_placeholders:
            errs.append(f"{where}: '{v}' is a placeholder; replace it with the model id the owner has chosen")
            return None
        return v.strip()

    if not isinstance(raw, dict):
        raise ModelSelectionError(f"models file {path}: the top level must be an object")
    unknown(raw, {"version", "providers"}, "$")
    if raw.get("version") != 1:
        errs.append("$.version: must be 1")
    provs: dict[str, ProviderModels] = {}
    praw = raw.get("providers")
    if not isinstance(praw, dict) or not praw:
        errs.append("$.providers: must be a non-empty object")
        praw = {}
    for name, body in sorted(praw.items()):
        where = f"$.providers.{name}"
        if name == "copilot":
            errs.append(f"{where}: {COPILOT_REMOVED}")
            continue
        if name not in REAL_PROVIDERS:
            errs.append(f"{where}: unknown provider (allowed: {list(REAL_PROVIDERS)})")
            continue
        if not isinstance(body, dict):
            errs.append(f"{where}: must be an object")
            continue
        unknown(body, {"selector", "tasks"}, where)
        selector = model_id(body["selector"], f"{where}.selector") if "selector" in body else None
        tasks: dict[str, str] = {}
        traw = body.get("tasks", {})
        if not isinstance(traw, dict):
            errs.append(f"{where}.tasks: must be an object")
            traw = {}
        for task, mid in sorted(traw.items()):
            if task not in TASKS:
                errs.append(f"{where}.tasks: unknown task '{task}' (allowed: {list(TASKS)})")
                continue
            m = model_id(mid, f"{where}.tasks.{task}")
            if m:
                tasks[task] = m
        provs[name] = ProviderModels(selector, tasks)
    if errs:
        raise ModelSelectionError(f"invalid models file {path}:\n  " + "\n  ".join(errs))
    return ModelsFile(path, provs)


# ---------------------------------------------------------------------------------------------------------- the recorded choice
def choice_path(out_dir: Path) -> Path:
    return llm_dir(out_dir) / CHOICE_FILE


def load_choices(out_dir: Path) -> list[dict]:
    p = choice_path(out_dir)
    if not p.is_file():
        return []
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ModelSelectionError(f"{p} is not valid JSON ({e}); delete it and run `legacy-graph llm choose-model --refresh`") from None
    ch = obj.get("choices") if isinstance(obj, dict) else None
    return [c for c in ch if isinstance(c, dict)] if isinstance(ch, list) else []


def stored_choice(out_dir: Path, provider: str, task: str) -> dict | None:
    return next((c for c in load_choices(out_dir) if c.get("provider") == provider and c.get("task") == task), None)


def save_choice(out_dir: Path, record: dict) -> None:
    rest = [c for c in load_choices(out_dir) if (c.get("provider"), c.get("task")) != (record["provider"], record["task"])]
    allc = sorted([*rest, record], key=lambda c: (c.get("provider", ""), c.get("task", "")))
    atomic_write_bytes(choice_path(out_dir), (json.dumps({"version": 1, "choices": allc}, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))


# ---------------------------------------------------------------------------------------------------------- the selection call
_DESCRIPTOR_KEYS = frozenset({"task", "requests", "p95_request_chars", "required_output_tokens", "strict_json"})
_ALLOWED_TOP = frozenset({"schema", "prompt_version", "temperature", "instructions", "task", "catalog", "choices", "response_schema"})


def task_descriptor(task: str, items: list[dict], max_output_tokens: int) -> dict:
    """Counts and sizes only: how many requests, the p95 size in characters of the canonical request, the output size, whether strict JSON is needed."""
    sizes = sorted(len(canonical(build_request(i["reference"], i["candidates"]))) for i in items)
    p95 = sizes[min(len(sizes) - 1, max(0, math.ceil(0.95 * len(sizes)) - 1))] if sizes else 0
    return {"task": task, "requests": len(items), "p95_request_chars": p95, "required_output_tokens": max_output_tokens, "strict_json": True}


def build_selection_request(descriptor: dict, catalog: list[dict]) -> dict:
    req = {"schema": SELECTION_SCHEMA, "prompt_version": SELECTION_PROMPT_VERSION, "temperature": 0, "instructions": SELECT_INSTRUCTIONS,
           "task": descriptor, "catalog": catalog, "choices": [c["id"] for c in catalog],
           "response_schema": {"keys": ["model", "reason"], "max_reason_chars": MAX_REASON_CHARS}}
    check_selection_allowed(req)
    return req


def check_selection_allowed(req: dict) -> None:
    """The allow-list of the selection call: the fixed fields, the five-field task descriptor and catalog entries of scalar metadata. No repository
    content can be added through here."""
    extra = sorted(set(req) - _ALLOWED_TOP)
    if extra:
        raise RequestNotAllowed(f"request field not allowed: selection.{extra[0]}")
    desc = req["task"]
    if set(desc) != _DESCRIPTOR_KEYS or desc["task"] not in TASKS or not all(isinstance(desc[k], int) and not isinstance(desc[k], bool)
                                                                           for k in ("requests", "p95_request_chars", "required_output_tokens")):
        raise RequestNotAllowed("request field not allowed: selection.task must be exactly the five-field task descriptor")
    for i, e in enumerate(req["catalog"]):
        for k, v in e.items():
            ok = isinstance(v, (str, int, float)) or (isinstance(v, list) and all(isinstance(x, str) for x in v))
            if not isinstance(k, str) or not ok or isinstance(v, bool):
                raise RequestNotAllowed(f"request field not allowed: selection.catalog[{i}].{k}")


def validate_selection(raw: str, choices: list[str]) -> tuple[str, str]:
    """(model id, reason) or ValueError. Strict like the adjudication response: exactly the two keys, the id one of the choices."""
    try:
        obj = json.loads(raw)
    except ValueError:
        raise ValueError("the answer is not valid JSON") from None
    if not isinstance(obj, dict) or set(obj) != {"model", "reason"}:
        raise ValueError("the answer must be an object with exactly the keys model and reason")
    m, r = obj["model"], obj["reason"]
    if not isinstance(m, str) or m not in choices:
        raise ValueError(f"model {m!r} is not in the catalog")
    if not isinstance(r, str) or len(r) > MAX_REASON_CHARS:
        raise ValueError("reason must be a short string")
    return m, " ".join(r.split())


# ---------------------------------------------------------------------------------------------------------- resolving
@dataclass(frozen=True)
class Choice:
    model: str
    mode: str                      # "pinned" | "auto"
    source: str                    # "pinned-file" | "replayed" | "selector" | "pinned-fallback"
    record: dict | None = None
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {"model": self.model, "mode": self.mode, "source": self.source, "notes": list(self.notes), **({"record": self.record} if self.record else {})}


def resolve_model(cfg: LlmCfg, config_path: Path, out_dir: Path, session: Session | None, task: str = "adjudicate", items: list[dict] | None = None,
                  refresh: bool = False, now=None) -> Choice:
    """The model for `task`. `session` is needed only when a selection call has to be made (it is None-safe for pinned mode and for a replay)."""
    if task not in TASKS:
        raise ModelSelectionError(f"unknown task '{task}' (allowed: {list(TASKS)})")
    mf = load_models_file(models_file_path(cfg, config_path))
    pm = mf.providers.get(cfg.provider)
    if pm is None:
        raise ModelSelectionError(f"the models file {mf.path} has no entry for provider '{cfg.provider}'")
    pinned = pm.tasks.get(task)
    if cfg.model_selection == "pinned":
        if not pinned:
            raise ModelSelectionError(f"llm.model_selection is 'pinned' but the models file {mf.path} has no model for provider '{cfg.provider}', task '{task}'")
        return Choice(pinned, "pinned", "pinned-file")
    rec = None if refresh else stored_choice(out_dir, cfg.provider, task)
    if rec is not None and isinstance(rec.get("model"), str) and rec["model"]:
        return Choice(rec["model"], "auto", "replayed", rec, ("replayed from llm/model-choice.json; `llm choose-model --refresh` chooses again",))
    if not pm.selector:
        raise ModelSelectionError(f"llm.model_selection is 'auto' but the models file {mf.path} has no selector for provider '{cfg.provider}'; "
                                  "add one or set llm.model_selection to 'pinned'")
    if session is None:
        raise ModelSelectionError("a model choice needs an open provider session")
    notes: list[str] = []
    catalog = session.list_models()
    if catalog is None:
        ids = sorted({pm.selector, *pm.tasks.values()})
        catalog, source = [{"id": i} for i in ids], "pinned-file"
        notes.append("the provider offers no model listing here: the catalog is the ids of the pinned models file")
    else:
        source = "api"
    descriptor = task_descriptor(task, items or [], cfg.max_output_tokens)
    request = build_selection_request(descriptor, catalog)
    choices = request["choices"]
    chosen, reason, rejected, fallback = None, "", None, None
    try:
        answer = session.chat("select", pm.selector, request, SELECT_MAX_OUTPUT_TOKENS, sha(canonical(request))[:16])
        chosen, reason = validate_selection(answer, choices)
    except (FatalProviderError, BudgetExhausted):
        raise
    except (AdjudicatorError, ValueError) as e:
        fallback = str(e)
        if "is not in the catalog" in fallback:
            rejected = fallback
    if chosen is None:
        if not pinned:
            raise ModelSelectionError(f"the selector model did not give a usable choice ({fallback}) and the models file has no pinned model for "
                                      f"provider '{cfg.provider}', task '{task}': failing closed")
        chosen, reason = pinned, f"fallback to the pinned task model: the selector's answer was rejected ({fallback})"
        notes.append(reason)
    stamp = (now or (lambda: datetime.datetime.now(datetime.timezone.utc)))().strftime("%Y-%m-%dT%H:%M:%SZ")
    record = {"provider": cfg.provider, "task": task, "model": chosen, "reason": reason, "selector": pm.selector, "catalog_source": source,
              "catalog_hash": catalog_hash(catalog), "catalog_size": len(catalog), "prompt_version": SELECTION_PROMPT_VERSION, "chosen_at": stamp,
              "source": "selector" if fallback is None else "pinned-fallback"}
    if rejected:
        record["rejected"] = rejected
    save_choice(out_dir, record)
    return Choice(chosen, "auto", record["source"], record, tuple(notes))
