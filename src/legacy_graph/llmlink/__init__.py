"""Cross-solution LLM linker, stage 1 (design doc section 8.2 and 8.3; `designs/llm-linker.md`): everything that needs no model.

  extract.py      interface summaries per solution and unresolved outbound references, read from a built database
  candidates.py   bounded candidate lists with reasons; the no-candidate log
  adjudicate.py   the adjudication interface, request and response schemas, cache; the mock, replay and recording adjudicators; the inert provider stub
  queue.py        the review queue, the decisions file, bulk approve and reject
  loading.py      guardrails and loading of LIKELY_* edges through the assembler; replay on rebuild; apply to a built database
  calibrate.py    labelled sets, precision and recall by threshold with Wilson intervals, a proposed threshold
  pipeline.py, cli.py   the stages and the `legacy-graph llm ...` command group

NO NETWORK: no module in this package imports a network library or an LLM SDK, and no code path opens a socket (tests/unit/test_llmlink_no_network.py
enforces both). Real calls are stage 2 and wait for the project owner's decisions.
"""
