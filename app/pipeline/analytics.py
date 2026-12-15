"""Deterministic meeting-performance metrics and a 0-100 effectiveness score.

Everything here is computed from the transcript timings and the extracted minutes,
so it is reproducible and explainable (each score component has a reason).
"""
from __future__ import annotations

import math


def parse_time(value) -> float | None:
    """'mm:ss' or 'h:mm:ss' -> seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        parts = [float(p) for p in str(value).strip().split(":")]
    except ValueError:
        return None
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return secs


def speaker_stats(segments: list[dict], names: dict[str, str]) -> list[dict]:
    stats: dict[str, dict] = {}
    prev_spk, run_start, run_end = None, 0.0, 0.0

    def close_run():
        if prev_spk is not None:
            s = stats[prev_spk]
            s["longest_monologue"] = max(s["longest_monologue"], run_end - run_start)

    for seg in segments:
        spk = seg["speaker"]
        st = stats.setdefault(spk, {"speaker": spk, "talk_seconds": 0.0, "turns": 0, "longest_monologue": 0.0, "words": 0})
        st["talk_seconds"] += max(0.0, seg["end"] - seg["start"])
        st["words"] += len(str(seg.get("text") or "").split())
        if spk != prev_spk:
            close_run()
            st["turns"] += 1
            prev_spk, run_start = spk, seg["start"]
        run_end = seg["end"]
    close_run()

    total = sum(s["talk_seconds"] for s in stats.values()) or 1.0
    out = []
    for s in sorted(stats.values(), key=lambda x: -x["talk_seconds"]):
        out.append(
            {
                "speaker": s["speaker"],
                "name": names.get(s["speaker"], s["speaker"]),
                "talk_seconds": round(s["talk_seconds"], 1),
                "share": round(s["talk_seconds"] / total, 3),
                "turns": s["turns"],
                "longest_monologue": round(s["longest_monologue"], 1),
                "words": s["words"],
                "words_per_minute": round(s["words"] / (s["talk_seconds"] / 60)) if s["talk_seconds"] >= 5 else None,
            }
        )
    return out


def balance_index(shares: list[float]) -> float:
    """Normalised entropy: 1.0 = everyone spoke equally, 0 = one person spoke."""
    n = len(shares)
    if n <= 1:
        return 0.0
    h = -sum(p * math.log(p) for p in shares if p > 0)
    return h / math.log(n)


def compute(
    segments: list[dict],
    names: dict[str, str],
    minutes: dict,
    duration: float,
    attendees: int,
    hourly_cost: float,
    has_agenda: bool,
    diarized: bool,
    followups: list[dict] | None = None,
) -> dict:
    speakers = speaker_stats(segments, names)
    speech = sum(s["talk_seconds"] for s in speakers)
    duration = duration or (segments[-1]["end"] if segments else 0.0)
    minutes_len = duration / 60 if duration else 0.0

    decisions = minutes.get("decisions", [])
    actions = minutes.get("action_items", [])
    open_q = minutes.get("open_questions", [])
    topics = minutes.get("topics", [])
    coverage = minutes.get("agenda_coverage", [])

    n_actions = len(actions)
    with_owner = sum(1 for a in actions if a.get("owner"))
    with_due = sum(1 for a in actions if a.get("due"))

    # Time spent on off-agenda topics (only meaningful when an agenda was given)
    off_agenda_secs, topic_secs = 0.0, 0.0
    for t in topics:
        s, e = parse_time(t.get("start")), parse_time(t.get("end"))
        if s is None or e is None or e <= s:
            continue
        topic_secs += e - s
        if not t.get("on_agenda", True):
            off_agenda_secs += e - s
    off_agenda_share = (off_agenda_secs / topic_secs) if topic_secs else None
    covered = sum(1 for c in coverage if c.get("covered"))
    coverage_share = (covered / len(coverage)) if coverage else None

    shares = [s["share"] for s in speakers]
    balance = balance_index(shares) if diarized and len(speakers) > 1 else None

    # ---------- Score ----------
    components: list[dict] = []
    tips: list[str] = []

    # 1. Outcomes: decisions + action items per 30 minutes (target: 2+)
    outcomes = len(decisions) + n_actions
    per_30 = outcomes / max(minutes_len / 30, 1 / 3) if minutes_len else outcomes
    comp = min(per_30 / 2, 1.0)
    components.append({"key": "outcomes", "label": "Outcomes", "weight": 25, "value": comp,
                       "detail": f"{len(decisions)} decisions, {n_actions} action items"})
    if outcomes == 0:
        tips.append("No decisions or action items were recorded. End each meeting by stating what was decided and who does what.")

    # 2. Accountability: action items have an owner and a deadline
    if n_actions:
        comp = 0.7 * (with_owner / n_actions) + 0.3 * (with_due / n_actions)
        detail = f"{with_owner}/{n_actions} with owner, {with_due}/{n_actions} with deadline"
        if with_owner < n_actions:
            tips.append(f"{n_actions - with_owner} of {n_actions} action items have no owner. Assign a name to every task before closing.")
        if with_due < n_actions:
            tips.append(f"{n_actions - with_due} of {n_actions} action items have no deadline.")
    else:
        comp = 0.5 if decisions else 0.0
        detail = "no action items"
    components.append({"key": "accountability", "label": "Accountability", "weight": 25, "value": comp, "detail": detail})

    # 3. Focus: agenda coverage and time spent on-agenda
    if has_agenda:
        parts = [x for x in (coverage_share, None if off_agenda_share is None else 1 - off_agenda_share) if x is not None]
        comp = sum(parts) / len(parts) if parts else 0.5
        detail_bits = []
        if coverage_share is not None:
            detail_bits.append(f"{covered}/{len(coverage)} agenda items covered")
        if off_agenda_share is not None:
            detail_bits.append(f"{round(off_agenda_share * 100)}% of time off-agenda")
        detail = ", ".join(detail_bits) or "agenda given"
        if coverage_share is not None and coverage_share < 1:
            tips.append(f"{len(coverage) - covered} agenda item(s) were not covered. Time-box agenda items or move them to the next meeting explicitly.")
        if off_agenda_share is not None and off_agenda_share > 0.25:
            tips.append(f"About {round(off_agenda_share * 100)}% of the discussion was off-agenda. Use a 'parking lot' for side topics.")
    else:
        comp = 0.5
        detail = "no agenda provided"
        tips.append("No agenda was provided. Sharing a short agenda beforehand lets the tool measure focus and usually shortens meetings.")
    components.append({"key": "focus", "label": "Focus", "weight": 20, "value": comp, "detail": detail})

    # 4. Participation balance (only if speakers were separated)
    if balance is not None:
        top = speakers[0]
        detail = f"balance {round(balance * 100)}%, top speaker {top['name']} {round(top['share'] * 100)}%"
        components.append({"key": "participation", "label": "Participation", "weight": 15, "value": balance, "detail": detail})
        if top["share"] > 0.6 and len(speakers) > 2:
            tips.append(f"{top['name']} spoke {round(top['share'] * 100)}% of the time. Invite quieter participants to contribute.")
        quiet = [s["name"] for s in speakers if s["share"] < 0.05]
        if quiet:
            tips.append(f"Barely spoke: {', '.join(quiet)}. Consider whether they needed to attend.")

    # 5. Clarity: share of issues that ended resolved
    total_issues = outcomes + len(open_q)
    comp = (outcomes / total_issues) if total_issues else 0.5
    components.append({"key": "clarity", "label": "Clarity", "weight": 15, "value": comp,
                       "detail": f"{len(open_q)} open questions left"})
    if len(open_q) > outcomes and open_q:
        tips.append("More questions were left open than resolved. Assign each open question an owner for follow-up.")

    # 6. Follow-through on previous meetings' action items (series only)
    follow = None
    if followups:
        weights = {"done": 1.0, "dropped": 1.0, "in_progress": 0.5, "not_discussed": 0.0}
        follow = sum(weights.get(f["status"], 0) for f in followups) / len(followups)
        n_done = sum(1 for f in followups if f["status"] == "done")
        missed = [f for f in followups if f["status"] == "not_discussed"]
        components.append({"key": "follow_through", "label": "Follow-through", "weight": 15, "value": follow,
                           "detail": f"{n_done}/{len(followups)} previous action items done, {len(missed)} not discussed"})
        if missed:
            tips.append(f"{len(missed)} action item(s) from previous meetings were not discussed. "
                        "Start the meeting with a 2-minute review of open action items.")
        stale = [f for f in followups if f.get("times_carried", 0) >= 3]
        if stale:
            tips.append(f"{len(stale)} action item(s) have been carried over 3+ meetings. Re-assign, re-scope or drop them.")

    if minutes_len > 60:
        tips.append(f"The meeting lasted {round(minutes_len)} minutes. Consider splitting long meetings or using a 45-minute default.")

    total_weight = sum(c["weight"] for c in components)
    score = round(sum(c["weight"] * c["value"] for c in components) / total_weight * 100) if total_weight else 0
    for c in components:
        c["value"] = round(c["value"], 3)

    cost = attendees * (duration / 3600) * hourly_cost if attendees and hourly_cost else None

    return {
        "duration_seconds": round(duration, 1),
        "speech_seconds": round(speech, 1),
        "silence_share": round(1 - speech / duration, 3) if duration else None,
        "speakers": speakers,
        "diarized": diarized,
        "balance_index": None if balance is None else round(balance, 3),
        "decisions": len(decisions),
        "action_items": n_actions,
        "action_items_with_owner": with_owner,
        "action_items_with_due": with_due,
        "open_questions": len(open_q),
        "agenda_coverage_share": None if coverage_share is None else round(coverage_share, 3),
        "off_agenda_share": None if off_agenda_share is None else round(off_agenda_share, 3),
        "cost": None if cost is None else round(cost),
        "follow_through": None if follow is None else round(follow, 3),
        "score": score,
        "score_components": components,
        "tips": tips,
    }
