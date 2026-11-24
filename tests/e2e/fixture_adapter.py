"""A tiny adapter that follows the adapter contract, for end-to-end tests. Standard library only.

    python fixture_adapter.py --repo-name aqs --repo-path <dir> --out <dir> [--mode ok|fail|sleep]

Reads *.sql files under the repository and writes nodes.jsonl, edges.jsonl, errors.jsonl in --out:
  * usp_*.sql           -> StoredProcedure node, READS edges to every `FROM|JOIN dbo.X`
  * `CREATE TABLE dbo.X` -> Table node
  * files containing SYNTAX_ERROR -> an errors.jsonl record (a per-file parse failure, not an infrastructure failure)
It deliberately also emits one invalid node and (through READS to an undefined table) one dangling edge, so the pipeline's
rejection path is exercised.
"""
import argparse
import json
import os
import re
import sys
import time

PRODUCER = "fixture-sql@1.0"


def write(path, recs):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for r in recs:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--mode", default="ok")
    a = ap.parse_args()
    if a.mode == "fail":
        print("fixture adapter: simulated infrastructure failure", file=sys.stderr)
        return 3
    if a.mode == "sleep":
        time.sleep(30)
    nodes, edges, errors = [], [], []
    for cur, dirs, files in os.walk(a.repo_path):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "graph-out"))
        for fn in sorted(files):
            if not fn.lower().endswith(".sql"):
                continue
            rel = os.path.relpath(os.path.join(cur, fn), a.repo_path).replace(os.sep, "/")
            qual = f"{a.repo_name}/{rel}"
            text = open(os.path.join(cur, fn), encoding="utf-8", errors="replace").read()
            if "SYNTAX_ERROR" in text:
                errors.append({"producer": PRODUCER, "file": qual, "line": 1, "message": "cannot parse"})
                continue
            m = re.search(r"CREATE\s+TABLE\s+dbo\.(\w+)", text, re.I)
            if m:
                nodes.append({"type": "node", "id": f"sqltable:_.dbo.{m.group(1).lower()}", "label": "Table",
                              "props": {"name": m.group(1)}, "file": qual, "line": 1, "producer": PRODUCER})
            if fn.lower().startswith("usp_"):
                name = fn[:-4]
                pid = f"sqlproc:_.dbo.{name.lower()}"
                nodes.append({"type": "node", "id": pid, "label": "StoredProcedure", "props": {"name": name},
                              "file": qual, "line": 1, "producer": PRODUCER})
                for no, line in enumerate(text.splitlines(), 1):
                    for t in re.findall(r"(?:FROM|JOIN)\s+dbo\.(\w+)", line, re.I):
                        edges.append({"type": "edge", "rel": "READS", "from": pid, "to": f"sqltable:_.dbo.{t.lower()}",
                                      "evidence": {"file": qual, "line": no, "snippet": line.strip()},
                                      "evidence_class": "parser", "confidence": 1.0, "producer": PRODUCER})
    nodes.append({"type": "node", "id": "sqltable:_.dbo.bad", "label": "NotALabel", "props": {"name": "bad"}, "producer": PRODUCER})
    write(os.path.join(a.out, "nodes.jsonl"), nodes)
    write(os.path.join(a.out, "edges.jsonl"), edges)
    if errors:
        write(os.path.join(a.out, "errors.jsonl"), errors)
    return 0


if __name__ == "__main__":
    sys.exit(main())
