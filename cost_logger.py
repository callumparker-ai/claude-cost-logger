"""Claude API cost logger.

Wrap an Anthropic client once and every call it makes is written to a JSONL log with the model, the token counts
(including prompt-cache reads and writes), the script and function that made the call, the job it belongs to and the
cost at list price. A one-line daily summary can then be posted to a chat channel so spend never drifts unnoticed.

    from anthropic import Anthropic
    import cost_logger

    client = cost_logger.instrument(Anthropic())
    client.messages.create(model="claude-sonnet-4-5", max_tokens=200, messages=[...])

    print(cost_logger.daily_line())
    # Claude API today: $0.84 (37 calls) | top: clip_ranker $0.41, recap $0.30, weekly_report $0.08 | by job: ...

    python cost_logger.py 7        # breakdown by script for the last 7 days

Design rules:
  * Logging must never break the pipeline that calls it: every failure inside the logger is swallowed.
  * An unknown model is costed at the most expensive rate, so spend is never under-counted.
  * Calls are credited to the script that asked for them, not to shared helper functions.
"""
from __future__ import annotations

import datetime as dt
import inspect
import json
import os
import sys
import threading
from pathlib import Path

LOG = Path(os.environ.get("COST_LOG", Path(__file__).resolve().parent / "logs" / "api_usage.jsonl"))

# $ per 1M tokens: (input, output, cache read). Check https://www.anthropic.com/pricing and update when prices change.
PRICES = {
    "claude-opus-4": (15.0, 75.0, 1.50),
    "claude-sonnet-4": (3.0, 15.0, 0.30),
    "claude-haiku-4": (1.0, 5.0, 0.10),
}
FALLBACK = max(PRICES.values())          # unknown model: count it at the dearest rate rather than undercount

# Calling script -> job. Lets one summary say what each part of the system costs.
JOBS = {
    "clip_ranker": "clips",
    "rule_gate": "clips",
    "recap": "recaps",
    "weekly_report": "weekly",
}

# Shared helpers: a call made inside one of these is credited to whoever called the helper.
HELPERS = {"ask_claude", "ask_with_tool", "create", "stream", "final", "__enter__"}

_lock = threading.Lock()


def price(model: str) -> tuple[float, float, float]:
    m = str(model or "")
    for prefix, p in PRICES.items():
        if m.startswith(prefix):
            return p
    return FALLBACK


def cost(model: str, inp: int, out: int, cache_read: int = 0, cache_write: int = 0) -> float:
    """List-price cost in dollars. 5-minute cache writes are billed at 1.25x the input rate."""
    pi, po, pc = price(model)
    return (inp * pi + out * po + cache_read * pc + cache_write * pi * 1.25) / 1e6


def _caller() -> str:
    """'script.function' of the first frame outside this module, the SDK and the shared helpers."""
    for fr in inspect.stack()[2:]:
        f = fr.filename.replace("\\", "/")
        if f.endswith("/cost_logger.py") or "/site-packages/" in f or "<" in f:
            continue
        if fr.function in HELPERS:
            continue
        return f"{Path(f).stem}.{fr.function}"
    return Path(sys.argv[0] or "?").stem


def _job(caller: str) -> str:
    return JOBS.get(caller.split(".")[0], JOBS.get(Path(sys.argv[0] or "").stem, "other"))


def _field(usage, name: str) -> int:
    if usage is None:
        return 0
    if isinstance(usage, dict):
        return int(usage.get(name) or 0)
    return int(getattr(usage, name, None) or 0)


def record(model: str, usage, purpose: str = "", caller: str | None = None, job: str | None = None) -> dict | None:
    """Log one call. `usage` is the response's usage object (or a dict with the same field names)."""
    try:
        who = caller or _caller()
        inp, out = _field(usage, "input_tokens"), _field(usage, "output_tokens")
        cr, cw = _field(usage, "cache_read_input_tokens"), _field(usage, "cache_creation_input_tokens")
        row = {
            "at": dt.datetime.now().isoformat(timespec="seconds"),
            "caller": who,
            "job": job or _job(who),
            "purpose": purpose,
            "model": str(model),
            "in": inp, "out": out, "cache_read": cr, "cache_write": cw,
            "cost": round(cost(model, inp, out, cr, cw), 6),
        }
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with _lock, open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        return row
    except Exception:
        return None                      # logging must never break a pipeline


def instrument(client):
    """Wrap client.messages.create and client.messages.stream so every call is recorded. Safe to call twice."""
    msgs = client.messages
    if getattr(msgs, "_cost_logged", False):
        return client
    orig_create, orig_stream = msgs.create, msgs.stream

    def create(*a, **k):
        m = orig_create(*a, **k)
        if hasattr(m, "usage"):
            record(getattr(m, "model", k.get("model")), m.usage)
        return m

    def stream(*a, **k):
        mgr = orig_stream(*a, **k)

        class _Manager:
            def __enter__(self):
                st = mgr.__enter__()
                orig_final = st.get_final_message

                def final():
                    m = orig_final()
                    record(getattr(m, "model", k.get("model")), m.usage)
                    return m

                st.get_final_message = final
                return st

            def __exit__(self, *exc):
                return mgr.__exit__(*exc)

        return _Manager()

    msgs.create, msgs.stream, msgs._cost_logged = create, stream, True
    return client


def rows(since: str) -> list[dict]:
    if not LOG.exists():
        return []
    out = []
    for line in LOG.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("at", "") >= since:
            out.append(r)
    return out


def by_script(rs: list[dict]) -> list[tuple[str, dict]]:
    agg: dict[str, dict] = {}
    for r in rs:
        a = agg.setdefault(r["caller"].split(".")[0], {"calls": 0, "in": 0, "out": 0, "cost": 0.0, "models": set()})
        a["calls"] += 1
        a["in"] += r["in"]
        a["out"] += r["out"]
        a["cost"] += r["cost"]
        a["models"].add(r["model"])
    return sorted(agg.items(), key=lambda kv: -kv[1]["cost"])


def daily_line(day: dt.date | None = None) -> str:
    """One line for a chat channel: today's spend, the top three scripts and the split by job."""
    day = day or dt.date.today()
    rs = [r for r in rows(day.isoformat()) if r["at"][:10] == day.isoformat()]
    total = sum(r["cost"] for r in rs)
    top = ", ".join(f"{k} ${v['cost']:.2f}" for k, v in by_script(rs)[:3]) or "none"
    line = f"Claude API today: ${total:.2f} ({len(rs)} calls) | top: {top}"
    jobs: dict[str, float] = {}
    for r in rs:
        jobs[r.get("job") or "other"] = jobs.get(r.get("job") or "other", 0.0) + r["cost"]
    if jobs:
        line += " | by job: " + ", ".join(f"{k} ${v:.2f}" for k, v in sorted(jobs.items(), key=lambda kv: -kv[1]))
    return line


if __name__ == "__main__":
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    since = (dt.date.today() - dt.timedelta(days=days - 1)).isoformat()
    rs = rows(since)
    print(f"Since {since}: {len(rs)} logged calls")
    for name, v in by_script(rs):
        print(f"  {name:24} {v['calls']:4} calls  in {v['in']:>9,}  out {v['out']:>8,}  ${v['cost']:.3f}  "
              f"{', '.join(sorted(v['models']))}")
    print(daily_line())
