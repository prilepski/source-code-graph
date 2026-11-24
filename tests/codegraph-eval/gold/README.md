# codegraph adapter gold sample

Method, results and limits are in `designs/codegraph-accuracy.md`. This directory holds the labels (`dnn-gold.json`); the scorer is `../cg_gold.py`
(`python cg_gold.py` from `tests/codegraph-eval`, with codegraph installed) and the tests are `../test_cg_gold.py`.

* `precision.sample`: 120 edges of the adapter's first run on Dnn.Platform (seeded, stratified), each labelled `TP` or `FP` after reading the source around
  the reference. The adapter has since changed because of what the review found, so the scorer asks two things: every `TP` is still claimed at confidence 0.5 or more,
  and every `FP` is dropped or demoted below 0.5. `SKIP` marks an edge whose file is now excluded on purpose.
* `recall`: 10 methods drawn from the codegraph index independent of its edges, each read in full; `calls`, `instantiates` and `uses_type` list what targets
  repository code (a type that is instantiated is not repeated under `uses_type`). Matching is by the target's fully qualified name suffix.
* The adjudicator is an AI assistant; nobody has reviewed the labels. The corpus must be at the pinned commit (the scorer checks).
