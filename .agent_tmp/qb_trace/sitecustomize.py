import os, time, traceback
_orig_replace = os.replace
_LOG = r"E:\superTrader\.agent_tmp\qb_trace.log"
def _trace_replace(src, dst, *a, **k):
    try:
        s, d = str(src), str(dst)
        if "quote_bus.json" in s or "quote_bus.json" in d:
            with open(_LOG, "a", encoding="utf-8") as f:
                f.write("%s pid=%s %s -> %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), s, d))
                f.write("".join(traceback.format_stack()[-18:]) + "\n")
    except Exception:
        pass
    return _orig_replace(src, dst, *a, **k)
os.replace = _trace_replace
