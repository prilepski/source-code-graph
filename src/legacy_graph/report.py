"""Coverage and rejection reports written to <output>/reports/."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from .assemble import Assembled
from .jsonl import write_jsonl
from .output import atomic_write_text

MAX_REJECTIONS_LISTED = 10_000


def coverage(data: Assembled, classification: dict[str, dict], timings: dict[str, float], adapters: dict | None = None,
             linkers: dict | None = None, breakdown: dict | None = None) -> dict:
    nodes_by = Counter((n["label"], n["origin"]) for n in data.nodes)
    edges_by = Counter((e["rel"], e["evidence_class"]) for e in data.edges)
    producers = Counter(n["producer"] for n in data.nodes)
    edge_producers = Counter(e["producer"] for e in data.edges)
    return {
        "nodes": len(data.nodes), "edges": len(data.edges),
        "nodes_by_label_and_origin": {f"{l}/{o}": c for (l, o), c in sorted(nodes_by.items())},
        "edges_by_rel_and_evidence": {f"{r}/{e}": c for (r, e), c in sorted(edges_by.items())},
        "node_producers": dict(sorted(producers.items())),
        "edge_producers": dict(sorted(edge_producers.items())),
        "rejected": len(data.rejections), "rejection_summary": data.rejection_summary(),
        "parse_errors": len(data.errors), "unresolved_references": len(data.unresolved),
        "duplicate_nodes_merged": data.duplicate_nodes, "duplicate_edges_dropped": data.duplicate_edges,
        "property_conflicts": data.prop_conflicts,
        "classification": classification,
        "adapters": adapters or {},
        "linkers": linkers or {},
        "unresolved_by_kind": dict(sorted(Counter(u.get("kind", "?") for u in data.unresolved).items())),
        "seconds": {k: round(v, 3) for k, v in timings.items()},
        "by_adapter": (breakdown or {}).get("by_adapter", {}),
        "by_technology": (breakdown or {}).get("by_technology", {}),
    }


def _adapter_lines(st: dict) -> list[str]:
    """A readable summary of an adapter's stats.json: top-level numbers, then one line per nested group."""
    lines = []
    for k, v in sorted(st.items()):
        if isinstance(v, dict):
            lines.append(f"- {k}: " + ", ".join(f"{a}={_fmt(b)}" for a, b in sorted(v.items())))
        elif isinstance(v, list):
            continue
        else:
            lines.append(f"- {k}: {_fmt(v)}")
    return lines


def _fmt(v) -> str:
    if isinstance(v, dict):
        return "{" + ", ".join(f"{a}={_fmt(b)}" for a, b in sorted(v.items())) + "}"
    return f"{v:,}" if isinstance(v, int) and not isinstance(v, bool) else str(v)


def _breakdown_lines(cov: dict) -> list[str]:
    """Per adapter and per technology: nodes, edges, unresolved (and by reason), parse errors. The same numbers as the viewer's Coverage view."""
    out: list[str] = []
    if cov.get("by_adapter"):
        out += ["", "## By adapter (the producer of each row)", "", "| adapter | nodes | edges | unresolved | parse errors |", "|---|---|---|---|---|"]
        out += [f"| {p} | {d['nodes']:,} | {d['edges']:,} | {d['unresolved']['total']:,} | {d['parse_errors']:,} |" for p, d in cov["by_adapter"].items()]
        reasons = [f"- {p} / {kind}: {n:,}" for p, d in cov["by_adapter"].items() for kind, n in d["unresolved"]["by_kind"].items()]
        if reasons:
            out += ["", "Unresolved references by adapter and reason:", ""] + reasons
    if cov.get("by_technology"):
        out += ["", "## By technology", "", "A node counts under its own label, an edge and an unresolved reference under the node they start from; "
                "a parse error has no node, so parse errors appear per adapter only.", "",
                "| technology | nodes | edges | unresolved |", "|---|---|---|---|"]
        out += [f"| {t} | {d['nodes']:,} | {d['edges']:,} | {d['unresolved']['total']:,} |" for t, d in cov["by_technology"].items()]
        reasons = [f"- {t} / {kind}: {n:,}" for t, d in cov["by_technology"].items() for kind, n in d["unresolved"]["by_kind"].items()]
        if reasons:
            out += ["", "Unresolved references by technology and reason:", ""] + reasons
    return out


def markdown(cov: dict) -> str:
    out = ["# Coverage report", "", f"- nodes: {cov['nodes']:,}", f"- edges: {cov['edges']:,}",
           f"- rejected records: {cov['rejected']:,}", f"- per-file parse errors: {cov['parse_errors']:,}",
           f"- unresolved references: {cov['unresolved_references']:,}", ""]
    out += ["## Files by origin", "", "| repository | files | first-party | vendor | generated | demo | binary skipped |", "|---|---|---|---|---|---|---|"]
    for repo, c in sorted(cov["classification"].items()):
        o = c["by_origin"]
        out.append(f"| {repo} | {c['files']:,} | {o.get('first-party', 0):,} | {o.get('vendor', 0):,} | {o.get('generated', 0):,} | "
                   f"{o.get('demo', 0):,} | {c['binary_skipped']:,} |")
    out += ["", "## Nodes by label and origin", ""] + [f"- {k}: {v:,}" for k, v in cov["nodes_by_label_and_origin"].items()]
    out += ["", "## Edges by relationship and evidence class", ""] + [f"- {k}: {v:,}" for k, v in cov["edges_by_rel_and_evidence"].items()]
    for name, per_repo in sorted(cov.get("adapters", {}).items()):
        for repo, st in sorted(per_repo.items()):
            out += ["", f"## Adapter {name} on {repo}", ""] + _adapter_lines(st)
    if cov.get("linkers"):
        out += ["", "## Linkers", ""] + [f"- {name}: " + ", ".join(f"{k}={_fmt(v)}" for k, v in sorted(st.items())) for name, st in sorted(cov["linkers"].items())]
    out += _breakdown_lines(cov)
    if cov.get("unresolved_by_kind"):
        out += ["", "## Unresolved references by kind", ""] + [f"- {k}: {v:,}" for k, v in cov["unresolved_by_kind"].items()]
    if cov["rejection_summary"]:
        out += ["", "## Rejections (see rejected.jsonl)", ""] + [f"- {k}: {v:,}" for k, v in cov["rejection_summary"].items()]
    return "\n".join(out) + "\n"


def write_reports(reports_dir: Path, data: Assembled, classification: dict[str, dict], timings: dict[str, float],
                  adapters: dict | None = None, linkers: dict | None = None, breakdown: dict | None = None) -> dict:
    cov = coverage(data, classification, timings, adapters, linkers, breakdown)
    reports_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(reports_dir / "coverage.json", json.dumps(cov, indent=2, sort_keys=True) + "\n")
    atomic_write_text(reports_dir / "coverage.md", markdown(cov))
    write_jsonl(reports_dir / "rejected.jsonl", (r.as_dict() for r in data.rejections[:MAX_REJECTIONS_LISTED]))
    for repo, c in classification.items():
        atomic_write_text(reports_dir / f"classification-{repo}.json", json.dumps(c, indent=2, sort_keys=True) + "\n")
    return cov
