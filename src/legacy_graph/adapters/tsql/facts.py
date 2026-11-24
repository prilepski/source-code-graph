"""What the T-SQL scanners find in one file, before names are resolved against the repository."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

Parts = tuple[str, ...]          # name parts as written, unquoted, original case: ("dbo", "Orders")

ROUTINES = ("proc", "func", "trigger", "view")
LABELS = {"table": "Table", "view": "View", "proc": "StoredProcedure", "func": "Function", "trigger": "Trigger"}


@dataclass
class Column:
    name: str
    data_type: str | None = None
    nullable: bool | None = None
    identity: bool = False
    computed: bool = False
    primary_key: bool = False


@dataclass
class ForeignKey:
    columns: list[str]
    ref: Parts
    ref_columns: list[str]
    line: int
    name: str | None = None


@dataclass
class Definition:
    kind: str                     # table | view | proc | func | trigger | other
    parts: Parts                  # name as written
    line: int
    batch: int
    other: str | None = None      # for kind == other: synonym | sequence | type | schema | ...
    columns: list[Column] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    props: dict = field(default_factory=dict)      # function_kind, memory_optimized, parameters, ...
    trigger_table: Parts | None = None
    history_table: Parts | None = None
    synonym_for: Parts | None = None
    use_db: str | None = None     # database set by a preceding USE in the file


@dataclass
class Ref:
    kind: str                     # read | write | exec | seq
    parts: Parts
    line: int
    batch: int
    owner: int | None             # index into FileFacts.definitions (routine or table), None = file level
    snippet: str = ""
    dynamic: bool = False         # found inside the literal of EXEC('...') / sp_executesql
    maybe_alias: bool = False     # one-part name that is also an alias or CTE name in the batch
    unresolved_var: bool = False  # a $(Variable) in the name that has no value
    engine: str = "scan"          # scan | fluff | both
    use_db: str | None = None     # database set by a preceding USE in the file


@dataclass
class BatchInfo:
    index: int
    start_line: int
    parse: str = "unavailable"    # ok | degraded | skipped_size | unavailable | error
    note: str = ""


@dataclass
class FileFacts:
    path: str
    size: int = 0
    definitions: list[Definition] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    batches: list[BatchInfo] = field(default_factory=list)
    includes: list[tuple[str, int]] = field(default_factory=list)
    alter_foreign_keys: list[tuple[Parts, ForeignKey]] = field(default_factory=list)    # ALTER TABLE t ADD ... FOREIGN KEY
    ddl_names: list[Parts] = field(default_factory=list)    # names mentioned by DDL only (index/ALTER TABLE targets, trigger tables, FK targets)
    variables: dict[str, str] = field(default_factory=dict)
    dynamic_sites: int = 0        # EXEC(...) / sp_executesql occurrences, parsed or not
    dynamic_literal_sites: int = 0
    use_databases: list[str] = field(default_factory=list)
    clean_lex: bool = True
    tokens: int = 0
    seconds: float = 0.0
    from_cache: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "FileFacts":
        def tup(x):
            return tuple(x) if x is not None else None
        defs = []
        for x in d["definitions"]:
            x = dict(x)
            x["parts"] = tup(x["parts"])
            x["trigger_table"], x["history_table"], x["synonym_for"] = (tup(x[k]) for k in ("trigger_table", "history_table", "synonym_for"))
            x["columns"] = [Column(**c) for c in x["columns"]]
            x["foreign_keys"] = [ForeignKey(**{**f, "ref": tup(f["ref"])}) for f in x["foreign_keys"]]
            defs.append(Definition(**x))
        refs = [Ref(**{**r, "parts": tup(r["parts"])}) for r in d["refs"]]
        alters = [(tup(t), ForeignKey(**{**fk, "ref": tup(fk["ref"])})) for t, fk in d["alter_foreign_keys"]]
        return cls(**{**d, "ddl_names": [tup(x) for x in d["ddl_names"]], "definitions": defs, "refs": refs, "batches": [BatchInfo(**b) for b in d["batches"]],
                      "includes": [tuple(i) for i in d["includes"]], "alter_foreign_keys": alters})
