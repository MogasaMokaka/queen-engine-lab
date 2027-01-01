"""Phase 7: Daily 07:30 EAT Telegram report from public queen-engine-lab results.

Reads public JSON files over HTTPS (no key on phone) and sends one short summary:
  - games count
  - each loss with its reason in one line
  - what was fixed (openings / systematic fixes)
  - what is being tested
  - mistake exam score
"""

import json
import urllib.request
from datetime import datetime

from bot.settings import TZ

RAW_BASE = "https://raw.githubusercontent.com/MogasaMokaka/queen-engine-lab/main/cloud"
REPORT_HOUR = 7
REPORT_MINUTE = 30


def _fetch_json(url: str, timeout: int = 15) -> dict | None:
    req = urllib.request.Request(url, headers={"User-Agent": "queen-engine-phone/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def build_daily_report(
    analysis: dict | None = None,
    openings: dict | None = None,
    fixes: dict | None = None,
    exam: dict | None = None,
    state: dict | None = None,
    games_count: int | None = None,
) -> str:
    if analysis is None:
        analysis = _fetch_json(f"{RAW_BASE}/results/daily/analysis.json") or {}
    if openings is None:
        openings = _fetch_json(f"{RAW_BASE}/results/daily/opening_fixes.json") or {}
    if fixes is None:
        fixes = _fetch_json(f"{RAW_BASE}/results/daily/play_fixes.json") or {}
    if exam is None:
        exam = _fetch_json(f"{RAW_BASE}/results/daily/exam_results.json") or {}
    if state is None:
        state = _fetch_json(f"{RAW_BASE}/state.json") or {}

    mistakes = analysis.get("mistakes") or []
    tech_losses = analysis.get("technical_losses") or []

    lines = ["🌅 Daily Learning Report (07:30 EAT)"]
    if games_count is not None:
        lines.append(
            f"Games: {games_count} | Chess mistakes: {len(mistakes)} | Tech losses: {len(tech_losses)}"
        )
    else:
        lines.append(f"Chess mistakes: {len(mistakes)} | Technical losses: {len(tech_losses)}")

    if tech_losses:
        lines.append("")
        lines.append("Technical problems (NOT chess mistakes):")
        for t in tech_losses[:5]:
            lines.append(f"• {t.get('id', '?')} vs {t.get('opponent', '?')}: {t.get('status', 'timeout')}")

    if mistakes:
        lines.append("")
        lines.append("Chess mistakes:")
        for x in mistakes[-6:]:
            lines.append(
                f"• {x.get('id', '?')} ({x.get('result', '?')}) vs {x.get('opponent', '?')}: "
                f"move {x.get('move_no', '?')} {x.get('played', '?')} → {x.get('best_move', '?')} "
                f"[{x.get('reason', '?')}]"
            )
    else:
        lines.append("Chess mistakes: none found")

    fixed_parts = []
    if openings.get("bad_lines"):
        fixed_parts.append(f"{len(openings['bad_lines'])} bad book line(s) queued")
    if openings.get("early_exits"):
        fixed_parts.append(f"{len(openings['early_exits'])} early opening reply(s) queued")
    for p in (fixes.get("proposed") or [])[:2]:
        what = p.get("job_hint") or p.get("title")
        if p.get("reason"):  # a missing field is left out, it never stops the report
            fixed_parts.append(f"{p['reason']} x{p.get('count', '?')}" + (f" → {what}" if what else ""))
    lines.append("")
    lines.append("Fixed / queued: " + ("; ".join(fixed_parts) if fixed_parts else "none today"))

    now = state.get("now")
    next_job = state.get("next")
    if isinstance(now, dict) and now.get("title"):
        lines.append(f"Testing now: {now['title']} ({now.get('games', 0)}/{now.get('most', '?')} games)")
    elif next_job:
        lines.append(f"Testing next: {next_job}")
    else:
        lines.append("Testing now: GitHub queue idle")

    if exam:
        latest = sorted(exam.values(), key=lambda r: r.get("time", 0))[-1]
        n = latest.get("normal", {})
        p = latest.get("phone", {})
        lines.append(
            f"Mistake exam ({latest.get('label', '?')}): "
            f"normal {n.get('avoided', 0)}/{n.get('total', 0)} | "
            f"phone {p.get('avoided', 0)}/{p.get('total', 0)}"
        )
    else:
        lines.append("Mistake exam: pending first candidate run")

    return "\n".join(lines)


def maybe_send_daily(store, tg, now: datetime | None = None) -> bool:
    """Sends the 07:30 EAT report once per day."""
    now = now or datetime.now(TZ)
    if (now.hour, now.minute) < (REPORT_HOUR, REPORT_MINUTE):
        return False
    key = f"daily_learn_report:{now:%Y-%m-%d}"
    if store.get(key):
        return False
    text = build_daily_report()
    if tg.send(text):
        store.set(key, True)
        return True
    return False
