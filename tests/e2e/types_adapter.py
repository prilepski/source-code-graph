"""A stand-in for the codegraph adapter in the Phase 8 end-to-end test: it reads `class X` / `void M(` out of .cs files and writes DotnetType and DotnetMethod nodes.

    python types_adapter.py --repo-name NAME --repo-path DIR --out DIR

Standard library only. The ids and properties follow the codegraph adapter's (`dotnet:<assembly>:<fqn>`, props fqn / assembly), types are contained by their
files' namespace-qualified name, methods by their type, and a type is a member of the project that lists its file (`<Compile Include>`).
"""
import argparse
import json
import os
import re

PRODUCER = "fixture-types@1.0"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    nodes, edges = [], []
    for cur, dirs, files in os.walk(a.repo_path):
        dirs.sort()
        for fn in sorted(files):
            if not fn.endswith(".cs"):
                continue
            rel = os.path.relpath(os.path.join(cur, fn), a.repo_path).replace(os.sep, "/")
            text = open(os.path.join(cur, fn), encoding="utf-8").read()
            ns = re.search(r"namespace\s+([\w.]+)", text)
            ns = ns.group(1) if ns else ""
            for t in re.finditer(r"class\s+(\w+)", text):
                fqn = f"{ns}.{t.group(1)}" if ns else t.group(1)
                tid = f"dotnet:acme.web:{fqn}"
                nodes.append({"type": "node", "id": tid, "label": "DotnetType", "props": {"name": t.group(1), "fqn": fqn, "assembly": "acme.web"},
                              "file": f"{a.repo_name}/{rel}", "line": 1, "producer": PRODUCER})
                edges.append({"type": "edge", "rel": "MEMBER_OF_PROJECT", "from": tid, "to": f"project:{a.repo_name}/Web/Web.csproj",
                              "evidence_class": "structural", "confidence": 1.0, "producer": PRODUCER})
                for m in re.finditer(r"(?:void|ActionResult|string)\s+(\w+)\s*\(([^)]*)\)", text):
                    mid = f"{tid}.{m.group(1)}({m.group(2).replace(' ', '')})"
                    nodes.append({"type": "node", "id": mid, "label": "DotnetMethod", "props": {"name": m.group(1), "fqn": f"{fqn}.{m.group(1)}"},
                                  "file": f"{a.repo_name}/{rel}", "line": 2, "producer": PRODUCER})
                    edges.append({"type": "edge", "rel": "CONTAINS", "from": tid, "to": mid, "evidence_class": "structural", "confidence": 1.0, "producer": PRODUCER})
    os.makedirs(a.out, exist_ok=True)
    for name, recs in (("nodes.jsonl", nodes), ("edges.jsonl", edges)):
        with open(os.path.join(a.out, name), "w", encoding="utf-8", newline="\n") as f:
            for r in recs:
                f.write(json.dumps(r, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
