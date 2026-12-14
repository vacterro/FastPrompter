"""T-1616 exit probe (parent): spawn child, measure real process death."""
import json
import subprocess
import sys
import time

PY = sys.executable
CHILD = ".saipen/evidence/t1616/exit_probe_child.py"


def run(mode, timeout=120.0):
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [PY, CHILD, mode], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1)
    ready_at = None
    done_line = None
    try:
        for line in proc.stdout:
            if "EXIT_PROBE_READY" in line:
                ready_at = time.perf_counter() - t0
            if "EXIT_PROBE_DONE" in line:
                done_line = line.strip()
            if "EXIT_PROBE_ALIVE_AFTER_RETIRE" in line:
                break
        if mode == "close_quit":
            rc = proc.wait(timeout=timeout)
            death_ms = (time.perf_counter() - t0) * 1000.0
            return {"mode": mode, "exit_code": rc, "ready_s": round(ready_at or -1, 3),
                    "done_line": done_line, "total_ms_to_death": round(death_ms, 1),
                    "died": True}
        # retire_only: child deliberately stays alive; prove it, then kill our child.
        alive = proc.poll() is None
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        return {"mode": mode, "alive_after_retire": alive, "done_line": done_line,
                "ready_s": round(ready_at or -1, 3), "died": "killed-by-parent"}
    except subprocess.TimeoutExpired:
        proc.kill()
        return {"mode": mode, "died": False, "error": "timeout"}


results = [run("close_quit"), run("retire_only")]
print(json.dumps({"probe": "t1616 process-exit", "results": results}, indent=1))
