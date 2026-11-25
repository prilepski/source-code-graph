# Gold set for the iBATIS chain (SqlBatis)

`sqlbatis-gold.json`: adjudicated items for `tests/ibatis-eval/test_ibatis_gold.py`. See `designs/ibatis-accuracy.md` for the method.

- `calls_sample` (45) and `links_sample` (58): edges drawn with a fixed seed from the first complete run (CALLS to statements; all 13 EXECUTES, 25 READS, 20 WRITES from statements). Each was reviewed against the C# line, the statement element and the script that defines the object. All are labelled TP; the sample shows precision, it was not built to contain errors.
- `chains` (19): every caller to statement to procedure chain, read end to end. `provider_variant_caveat` marks the 4 reached from an Oracle test through the MSSQL procedure of the same statement id.
- `recall`: counts from an independent regex over the C# files and `<procedure>` elements, with the exact ids that are expected to stay unlinked and why.

**The adjudicator is an AI assistant (Claude), 2026-11-25. No human has reviewed these labels.** To review: open each item's source file at the cited line (`python ibatis_gold.py` prints the rebuilt graph's numbers) and change `label` to `FP` where the link is wrong; the test then fails and shows which items.
