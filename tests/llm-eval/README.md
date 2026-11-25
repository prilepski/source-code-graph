# Calibration fixture for the cross-solution LLM linker (Phase 9, stage 1)

`labels.jsonl` labels 27 unresolved references of the graph that `tests/llm_repo.py` builds (the real baseline repository `shop` plus a second, synthetic repository `legacy`).
Each record: the reference by its natural key (`from`, `kind`, `text`), `true` (the node id it really names, or `none`), `labeller`, `labeller_type`, `date`, `note`.

**All labels were made by an AI assistant (Claude), from the names, on 2026-11-25. No human has reviewed them.** 22 of the 27 references are in invented code (`legacy`, `note` says
"synthetic"); the other 5 are references of the baseline repository. This set demonstrates the calibration tooling (`legacy-graph llm calibrate`). It is **not** the hand-labelled set the design
requires, and nothing measured with it says how accurate any model is: the adjudicator in stage 1 is a rule-based mock.

`tests/e2e/test_llmlink_pipeline.py` keeps this file equal to the table in `tests/llm_repo.py` and checks that every label names a reference and a node that exist. A real calibration set is labelled by
a person, with `"labeller_type": "human"`; `calibrate` prints a warning on top of any report whose labels are not all human.

Run on the fixture (mock adjudicator, threshold 0.9): see "Calibration tooling and the synthetic fixture" in `designs/llm-linker.md`.
