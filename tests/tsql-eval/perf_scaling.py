import time, harness, corpus
ok = [n for n in ("01_simple_proc","03_cte_window_temp","07_scalar_fn","09_view_xdb_linked","13_cursor","19_if_exists_raiserror","25_modern_functions","02_dml_trycatch_exec")]
unit = [harness.preprocess(corpus.S[n]["sql"]).strip() for n in ok]
for lib in ("sqlglot", "sqlfluff"):
    harness.LIBS[lib](unit[0])
    for reps in (1, 4, 16, 48):
        # (a) many GO-separated batches in ONE file  (b) one big single batch (a long proc)
        many = "\nGO\n".join(unit * reps)
        t = time.perf_counter(); r = harness.LIBS[lib](many); d = time.perf_counter() - t
        print(f"{lib:9s} {len(many)/1024:6.1f} KB, {len(unit)*reps:4d} GO-batches: {d:6.2f}s  ({len(many)/1024/d:6.1f} KB/s) degraded={r['degraded']}")
# one long single-batch procedure body (worst case for non-linear parsers)
body = "\n".join("  SELECT c.Id, c.Name FROM dbo.Customers c JOIN dbo.Orders o ON o.CustomerId=c.Id WHERE c.Id = %d;" % i for i in range(400))
longproc = "CREATE PROCEDURE dbo.usp_Long AS\nBEGIN\n" + body + "\nEND"
for lib in ("sqlglot", "sqlfluff"):
    t = time.perf_counter(); r = harness.LIBS[lib](longproc); d = time.perf_counter() - t
    print(f"{lib:9s} one long proc {len(longproc)/1024:.1f} KB: {d:.2f}s degraded={r['degraded']} refs={sorted(r['refs'])}")
