"""A stand-in for the xml-ibatis adapter (Phase 5): writes the hand-built iBATIS layer of the agent baseline in the adapter contract.

    python synthetic_ibatis_adapter.py --repo-name shop --repo-path <dir> --out <dir> [--without-dotnet]

Standard library only. The data is `ibatis_layer.json` next to this file; every record is labelled with the producer `synthetic-ibatis@0`, so
nothing downstream can mistake it for adapter output. `--without-dotnet` leaves out the edges that start at .NET methods (for a build where
codegraph is not installed: those edges would dangle and be rejected).
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def write(path, recs):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for r in recs:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--without-dotnet", action="store_true")
    a = ap.parse_args()
    with open(os.path.join(HERE, "ibatis_layer.json"), encoding="utf-8") as f:
        layer = json.load(f)
    producer, repo = layer["producer"], a.repo_name
    nodes = [{"type": "node", "id": n["id"], "label": "IbatisStatement", "props": {"name": n["name"], **n["props"]}, "file": f"{repo}/{n['file']}",
              "line": n["line"], "origin": "first-party", "producer": producer} for n in layer["nodes"]]
    edges = []
    for e in layer["edges"]:
        if a.without_dotnet and e.get("needs_dotnet"):
            continue
        edges.append({"type": "edge", "rel": e["rel"], "from": e["from"], "to": e["to"], "evidence_class": e["evidence_class"], "confidence": e["confidence"],
                      "producer": producer, "evidence": {"file": f"{repo}/{e['file']}", "line": e["line"], "snippet": e["snippet"]}})
    unresolved = [{"from": u["from"], "text": u["text"], "kind": u["kind"], "file": f"{repo}/{u['file']}", "line": u["line"], "producer": producer}
                  for u in layer["unresolved"]]
    write(os.path.join(a.out, "nodes.jsonl"), nodes)
    write(os.path.join(a.out, "edges.jsonl"), edges)
    write(os.path.join(a.out, "unresolved.jsonl"), unresolved)
    return 0


if __name__ == "__main__":
    sys.exit(main())
