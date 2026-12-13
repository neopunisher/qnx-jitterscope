"""Optional: have an LLM narrate the blame chains for a human reader.

The analysis is deterministic; this only rewrites its findings as prose. Uses any
OpenAI-compatible chat endpoint: JSC_LLM_URL (default http://127.0.0.1:8090/v1),
JSC_LLM_MODEL (default "local"), JSC_LLM_KEY (optional bearer token).
"""
from __future__ import annotations

import json
import os
import urllib.request

from .analyze import Analysis, fmt_ns


def narrate(an: Analysis, su: dict) -> str:
    facts = [f"Task {su['rt_thread']}: {su['cycles']} cycles, period {fmt_ns(su['period_ns'])}, deadline "
             f"{fmt_ns(su['deadline_ns'])}, {su['misses']} misses, worst {fmt_ns(su['worst_late_ns'])} late."]
    for g in su["groups"][:4]:
        facts.append(f"{g['count']} misses: {g['title']} (culprit {g['culprit']}). Example: {g['example']} "
                     f"Suggested fix: {g['fix']}")
    prompt = ("You are a QNX real-time performance engineer. In at most 120 words, explain to a developer why "
              "their real-time task missed its deadlines and what to change, using only these findings from a "
              "QNX kernel trace analysis:\n\n" + "\n".join(facts))
    url = os.environ.get("JSC_LLM_URL", "http://127.0.0.1:8090/v1").rstrip("/") + "/chat/completions"
    body = json.dumps({"model": os.environ.get("JSC_LLM_MODEL", "local"), "max_tokens": 300, "temperature": 0.2,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
    if os.environ.get("JSC_LLM_KEY"):
        req.add_header("Authorization", "Bearer " + os.environ["JSC_LLM_KEY"])
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            out = json.load(r)
        return "LLM narration:\n" + out["choices"][0]["message"]["content"].strip()
    except Exception as e:  # never let the optional part break the report
        return f"(--llm: no answer from {url}: {e})"
