"""Extractive Persian draft for use without a text-generation API."""
import re
from collections import Counter

DUE = re.compile(r"(?:تا|حداکثر تا|موعد|ددلاین)\s+((?:پایان |آخر )?(?:امروز|فردا|پس[ ‌]?فردا|(?:یک|دو|سه|چهار|پنج)?[ ‌]?شنبه|جمعه|هفته|ماه)(?:[ ‌]+(?:بعد|آینده|دیگه|جاری))?|\d{1,4}/\d{1,2}/\d{1,4})(?!\w)")
ACTION = re.compile(r"\b(?:باید|موظف|مسئول|قرار شد|قراره|پیگیری کن|انجام بده|لطفاً|لطفا)\b")
DECISION = re.compile(r"\b(?:تصمیم گرفتیم|قرار شد|تصویب شد|توافق کردیم|نهایی شد)\b")
STOP = set("برای است این بود یک که از به در با تا رو را هم شده باید میشه کنیم قرار شد های می کنیم داریم هست خیلی".split())


def extract(segments, fmt):
    rows = []
    seen = set()
    for seg in segments:
        if (seg.get("decoder_loop") or seg.get("needs_review")) and not seg.get("reviewed"):
            continue
        for t in re.split(r"(?<=[.!؟?])\s+", seg["text"].strip()):
            key = re.sub(r"[\W_]+", "", t.lower())
            if key and key not in seen:
                seen.add(key)
                words = {w for w in re.findall(r"[\w‌]+", t.lower()) if len(w) > 2} - STOP
                rows.append((t, fmt(seg["start"]), words))
    counts = Counter(w for _, _, words in rows for w in words)
    actions, decisions, questions, topics, scores = [], [], [], [], []
    for i, (t, time, words) in enumerate(rows):
        due = DUE.search(t)
        if t.endswith(("؟", "?")):
            questions.append(t)
            continue
        if DECISION.search(t):
            decisions.append(dict(text=t, time=time))
        if (ACTION.search(t) or due) and not re.search(r"قرار نشد|نیازی نیست|نباید|لغو شد", t):
            actions.append(dict(task=t, owner=None, due=due[1] if due else None, time=time))
        score = sum(counts[w] for w in words) / max(1, len(words)) ** .5
        scores.append((score + 3 * bool(due or DECISION.search(t)), -i))
        if re.search(r"موضوع|دستور جلسه|بحث بعدی|در مورد|درباره", t):
            topics.append(dict(title=t[:110], start=time))
    selected = sorted(-i for _, i in sorted(scores, reverse=True)[:5])
    summary = "پیش‌نویس آفلاین • گزیدهٔ متن، نیازمند بازبینی"
    if any(s.get("needs_review") for s in segments):
        summary += " • بخش‌های علامت‌دار تا زمان تأیید از گزیده و وظایف کنار گذاشته شده‌اند."
    return dict(summary=summary,
                key_points=[rows[i][0] for i in selected], decisions=decisions,
                action_items=actions, open_questions=questions, topics=topics)
