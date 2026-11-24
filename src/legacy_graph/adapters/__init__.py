"""Built-in adapters. Each runs as a subprocess behind the adapter contract (design doc section 7):
`python -I -m legacy_graph.adapters.<name> --repo-name N --repo-path P --out DIR [...]`, writing nodes.jsonl, edges.jsonl,
errors.jsonl and unresolved.jsonl. They read untrusted repository files and never execute them."""
