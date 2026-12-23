"""Topic analysis and schedule building.

Two signals decide how important each curriculum topic is:

1. Keyword frequency in the PYQ papers and the textbook (always available).
2. A Groq model's relevance score per PYQ paper (only when GROQ_API_KEY is set).

Both are cached under backend/cache/ so the slow parts (extracting the
textbook PDF, calling the API) run once, not on every request. The schedule
itself is built deterministically from the scores, so it always has exactly
the requested number of days and only uses real curriculum topics.
"""

import json
import logging
import math
import os
import re
import threading

from utils import fingerprint, list_documents, load_documents

log = logging.getLogger(__name__)

PROMPT_VERSION = "2"
KEYWORD_VERSION = "1"
MAX_TOPICS_PER_DAY = 4

# --------------------------------------------------------------------------
# Curriculum
# --------------------------------------------------------------------------


def load_curriculum(path, subject="biology"):
    """Return a flat list of topics: {id, chapter, topic}, in syllabus order."""
    with open(path, "r", encoding="utf-8") as f:
        chapters = json.load(f).get(subject, {})
    topics = []
    for chapter, subtopics in chapters.items():
        for name in subtopics:
            topics.append({"id": len(topics) + 1, "chapter": chapter, "topic": name})
    return topics


# --------------------------------------------------------------------------
# Text cleanup
# --------------------------------------------------------------------------

_ENGLISH_HINTS = set(
    "the of is and in a to which what why how explain describe name give state "
    "write draw any two three one following with from for are an by its be this "
    "that their or as on between".split()
)
_GARBLED = re.compile(r"[$\{\}>\ufffd]")
_OPTION = re.compile(r"^\(?[A-Da-d]\)")


def english_lines(text):
    """Drop lines that are not English.

    The CBSE papers are bilingual, and their Hindi text comes out of the PDF
    as garbled Latin characters; it wastes tokens and confuses the model.
    """
    kept = []
    for line in text.splitlines():
        line = line.strip()
        if not line or _GARBLED.search(line):
            continue
        words = re.findall(r"[A-Za-z]+", line)
        if not words:
            continue
        if _OPTION.match(line) or any(w.lower() in _ENGLISH_HINTS for w in words):
            kept.append(line)
    return "\n".join(kept)


# --------------------------------------------------------------------------
# Keyword scoring
# --------------------------------------------------------------------------

_GENERIC_WORDS = {
    "types", "agencies", "examples", "problems", "strategies", "structure",
    "function", "events", "levels", "importance", "loss", "principles",
    "processes", "applications", "tools", "mechanism", "experiments", "growth",
    "e.g.", "humans", "birds", "case studies", "special modes",
    # words so common in any biology text that they say nothing about a topic
    "genetic", "species", "ecological", "primary", "secondary", "variation",
    "male", "female", "seed", "fruit", "embryo", "dna", "the dna", "rna",
    "molecular evidence", "active", "passive", "innate", "acquired",
}
_LEADING = re.compile(
    r"^(development|importance|loss|patterns|applications|tools|processes|"
    r"principles|regulation|evidences|mechanism|brief account|microbes|"
    r"common diseases|inheritance) (of|in|for|as|from)\s+",
    re.IGNORECASE,
)


def topic_terms(name):
    """Search phrases for one curriculum topic, e.g. 'Double Fertilization'."""
    name = name.replace("\u2019", "'")
    parts = re.split(r"[:;,()]|\band\b|\be\.g\.", name)
    terms = set()
    for part in [name] + parts:
        part = part.strip(" .-'")
        part = _LEADING.sub("", part).strip()
        if len(part) < 3 or part.lower() in _GENERIC_WORDS:
            continue
        terms.add(part)
    return sorted(terms)


def _normalize(text):
    return re.sub(r"[\s\-\u2010-\u2014]+", " ", text.replace("\u2019", "'"))


class _Corpus:
    """Text prepared once for fast, repeated phrase counting."""

    def __init__(self, texts):
        self.exact = _normalize(" \n".join(texts))
        self.lower = self.exact.lower()

    def count(self, term):
        term = _normalize(term)
        # Acronyms (DNA, AIDS, MTP) are matched case-sensitively, so "ART"
        # does not match "art" and "AIDS" does not match "aids".
        haystack, needle = (self.exact, term) if term.isupper() else (self.lower, term.lower())
        return len(re.findall(r"\b" + re.escape(needle) + r"s?\b", haystack))


def keyword_scores(topics, pyq_texts, book_texts):
    """Score each topic 0..5 by how often its phrases occur.

    PYQ frequency counts three times as much as textbook coverage.
    """
    pyq, book = _Corpus(pyq_texts), _Corpus(book_texts)
    raw_pyq, raw_book = {}, {}
    for t in topics:
        terms = topic_terms(t["topic"])
        norm = math.sqrt(len(terms)) or 1  # topics with many terms get no head start
        # log dampens very common words such as "DNA"
        raw_pyq[t["id"]] = sum(math.log1p(pyq.count(term)) for term in terms) / norm
        raw_book[t["id"]] = sum(math.log1p(book.count(term)) for term in terms) / norm

    max_pyq = max(raw_pyq.values(), default=0) or 1
    max_book = max(raw_book.values(), default=0) or 1
    return {
        t["id"]: round(
            5 * (0.75 * raw_pyq[t["id"]] / max_pyq + 0.25 * raw_book[t["id"]] / max_book), 3
        )
        for t in topics
    }


# --------------------------------------------------------------------------
# AI scoring (Groq)
# --------------------------------------------------------------------------


def build_topic_prompt(topics, paper_text):
    numbered = "\n".join(f"{t['id']}. {t['topic']} ({t['chapter']})" for t in topics)
    return (
        "Below is a numbered list of Class 12 Biology syllabus topics, followed by "
        "the text of a past exam question paper.\n\n"
        "For each topic that the paper actually asks about, give a score from 1 to 5 "
        "for how heavily it is examined (number of questions and marks). Leave out "
        "topics the paper does not ask about.\n\n"
        f"Topics:\n{numbered}\n\n"
        f"Question paper:\n---\n{paper_text}\n---\n\n"
        'Reply with JSON only, in this shape: {"topics": [{"id": 12, "score": 4}]}'
    )


def parse_topic_scores(content, valid_ids):
    """Turn the model's JSON reply into {topic_id: score}; ignore anything invalid."""
    data = json.loads(content)
    items = data.get("topics", []) if isinstance(data, dict) else data
    scores = {}
    if not isinstance(items, list):
        return scores
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            tid, score = int(item.get("id")), float(item.get("score"))
        except (TypeError, ValueError):
            continue
        if tid in valid_ids:
            scores[tid] = max(0.0, min(5.0, score))
    return scores


def ai_score_paper(client, model, topics, paper_text):
    kwargs = {}
    if model.startswith("openai/gpt-oss"):
        # Reasoning models: keep thinking short to save tokens and time.
        kwargs["reasoning_effort"] = "low"
    completion = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": "You analyse exam papers. You reply with JSON only."},
            {"role": "user", "content": build_topic_prompt(topics, paper_text)},
        ],
        response_format={"type": "json_object"},
        temperature=0.2,
        **kwargs,
    )
    return parse_topic_scores(
        completion.choices[0].message.content, {t["id"] for t in topics}
    )


# --------------------------------------------------------------------------
# Analysis with caching
# --------------------------------------------------------------------------


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


class TopicAnalyzer:
    def __init__(self, config, groq_client=None):
        self.config = config
        self.client = groq_client
        self.topics = load_curriculum(config.CURRICULUM_FILE_PATH)
        self._lock = threading.Lock()
        self._texts = None  # {path: text}, loaded on first cache miss

    @property
    def ai_enabled(self):
        return self.client is not None

    def _documents(self):
        if self._texts is None:
            self._texts = {}
            self._texts.update(load_documents(self.config.PYQS_DIR))
            self._texts.update(load_documents(self.config.TEXTBOOKS_DIR))
        return self._texts

    def _keyword_scores(self, pyq_paths, book_paths):
        cache_path = os.path.join(self.config.CACHE_DIR, "keyword_scores.json")
        key = fingerprint(
            pyq_paths + book_paths + [self.config.CURRICULUM_FILE_PATH], KEYWORD_VERSION
        )
        cached = _read_json(cache_path)
        if cached.get("key") == key:
            return {int(k): v for k, v in cached["scores"].items()}

        log.info("Computing keyword scores (first run can take ~30s for the textbook)")
        docs = self._documents()
        scores = keyword_scores(
            self.topics,
            [english_lines(docs[p]) for p in pyq_paths if p in docs],
            [docs[p] for p in book_paths if p in docs],
        )
        _write_json(cache_path, {"key": key, "scores": scores})
        return scores

    def _ai_scores(self, pyq_paths):
        """Average AI score per topic over the PYQ papers that succeeded."""
        cache_path = os.path.join(self.config.CACHE_DIR, "ai_scores.json")
        cache = _read_json(cache_path)
        model = self.config.GROQ_MODEL
        per_paper, failed = [], []
        for path in pyq_paths:
            key = fingerprint(
                [path, self.config.CURRICULUM_FILE_PATH], model, PROMPT_VERSION
            )
            if key in cache:
                per_paper.append({int(k): v for k, v in cache[key].items()})
                continue
            text = english_lines(self._documents().get(path, ""))
            if not text:
                continue
            try:
                log.info("Asking %s about %s", model, os.path.basename(path))
                scores = ai_score_paper(
                    self.client, model, self.topics, text[: self.config.AI_MAX_CHARS_PER_DOC]
                )
            except Exception as exc:  # network, rate limit, bad JSON...
                log.warning("AI analysis failed for %s: %s", os.path.basename(path), exc)
                failed.append(os.path.basename(path))
                continue
            cache[key] = scores
            _write_json(cache_path, cache)
            per_paper.append(scores)

        if not per_paper:
            return None, failed
        avg = {
            t["id"]: sum(p.get(t["id"], 0) for p in per_paper) / len(per_paper)
            for t in self.topics
        }
        return avg, failed

    def analyze(self):
        """Return ranked topics with scores, plus a description of the analysis."""
        with self._lock:
            pyq_paths = list_documents(self.config.PYQS_DIR)
            book_paths = list_documents(self.config.TEXTBOOKS_DIR)
            kw = self._keyword_scores(pyq_paths, book_paths)

            ai, failed = (None, [])
            if self.ai_enabled and pyq_paths:
                ai, failed = self._ai_scores(pyq_paths)

        if ai:
            combined = {tid: 0.7 * ai[tid] + 0.3 * kw.get(tid, 0) for tid in ai}
            source = "ai" if not failed else "ai-partial"
        else:
            combined = kw
            source = "keywords"

        ranked = [dict(t, score=round(combined.get(t["id"], 0), 2)) for t in self.topics]
        # Ties keep syllabus order, because sorted() is stable.
        ranked.sort(key=lambda t: t["score"], reverse=True)
        info = {
            "source": source,
            "model": self.config.GROQ_MODEL if ai else None,
            "papers": len(pyq_paths),
            "failedPapers": failed,
        }
        return ranked, info


# --------------------------------------------------------------------------
# Schedule
# --------------------------------------------------------------------------


def _priority_labels(ranked):
    n = len(ranked)
    labels = {}
    for i, t in enumerate(ranked):
        labels[t["id"]] = "high" if i < n / 3 else "medium" if i < 2 * n / 3 else "low"
    return labels


def _split_days(sessions, days):
    """Split sessions, in order, into `days` groups of roughly equal effort."""
    groups = []
    i = 0
    for d in range(days):
        days_left = days - d
        remaining = sessions[i:]
        target = sum(s["effort"] for s in remaining) / days_left
        group, effort = [], 0.0
        # leave at least one session for each day still to come
        while i < len(sessions) - (days_left - 1):
            nxt = sessions[i]["effort"]
            if group and effort + nxt / 2 > target:
                break
            group.append(sessions[i])
            effort += nxt
            i += 1
        groups.append(group)
    return groups


def build_schedule(ranked, days, target_score):
    """Make a day-by-day plan.

    - Coverage grows with the target score: topics are taken in order of
      importance until they cover enough of the total weight. 90%+ means
      everything. Whatever does not fit is returned as `optional`.
    - About a fifth of the days at the end are revision, with a full mock
      test on the last day when there are 5 or more days.
    - Study days follow syllabus order, so related topics stay together.
    """
    if days < 1:
        raise ValueError("days must be at least 1")
    labels = _priority_labels(ranked)

    revision_days = 0 if days <= 2 else max(1, round(days * 0.2))
    mock_day = days >= 5
    study_days = days - revision_days

    # 1. Choose topics
    weights = [t["score"] + 0.5 for t in ranked]  # floor so 0-score topics count
    total = sum(weights) or 1
    coverage = 1.0 if target_score >= 90 else min(1.0, target_score / 100 + 0.15)
    selected, share = [], 0.0
    for t, w in zip(ranked, weights):
        if share >= coverage:
            break
        selected.append(t)
        share += w / total
    capacity = study_days * MAX_TOPICS_PER_DAY
    selected = selected[:capacity]
    chosen = {t["id"] for t in selected}
    optional = [t for t in ranked if t["id"] not in chosen]

    # 2. Study sessions, in syllabus order
    by_syllabus = sorted(selected, key=lambda t: t["id"])
    sessions = [
        {
            "text": t["topic"],
            "chapter": t["chapter"],
            "priority": labels[t["id"]],
            "effort": 1 + t["score"] / 5,
            "id": t["id"],
        }
        for t in by_syllabus
    ]
    # Spare days go to extra practice on the most important topics.
    extra_round = 0
    while len(sessions) < study_days and selected:
        for t in selected:  # selected is in importance order
            if len(sessions) >= study_days:
                break
            label = "Solve PYQs on" if extra_round == 0 else "Deep revision of"
            practice = {
                "text": f"{label} {t['topic']}",
                "chapter": t["chapter"],
                "priority": labels[t["id"]],
                "effort": 1.0,
                "id": t["id"],
            }
            # place it right after the last session for that topic
            pos = max(i for i, s in enumerate(sessions) if s["id"] == t["id"]) + 1
            sessions.insert(pos, practice)
        extra_round += 1

    schedule = []
    for group in _split_days(sessions, study_days):
        items = [{k: s[k] for k in ("text", "chapter", "priority")} for s in group]
        if not items:
            items = [{"text": "Catch-up and self-test", "chapter": None, "priority": None}]
        schedule.append({"type": "study", "items": items})

    # 3. Revision days: chapters, most important first
    chapter_score = {}
    for t in selected:
        chapter_score[t["chapter"]] = chapter_score.get(t["chapter"], 0) + t["score"]
    chapters = sorted(chapter_score, key=chapter_score.get, reverse=True)
    plain_revision = revision_days - (1 if mock_day else 0)
    if plain_revision > 0 and chapters:
        per_day = math.ceil(len(chapters) / plain_revision)
        for d in range(plain_revision):
            picked = [chapters[(d * per_day + k) % len(chapters)] for k in range(per_day)]
            picked = list(dict.fromkeys(picked))
            verb = "Revise" if d * per_day < len(chapters) else "Solve PYQs:"
            items = [{"text": f"{verb} {c}", "chapter": c, "priority": None} for c in picked]
            schedule.append({"type": "revision", "items": items})
    if mock_day:
        schedule.append(
            {
                "type": "mock",
                "items": [
                    {"text": "Full mock test: one timed past paper", "chapter": None, "priority": None},
                    {"text": "Review mistakes and weak topics", "chapter": None, "priority": None},
                ],
            }
        )

    for n, day in enumerate(schedule, start=1):
        day["day"] = n
        day["topics"] = [i["text"] for i in day["items"]]  # simple form, as before

    return {
        "schedule": schedule,
        "optional": [{"topic": t["topic"], "chapter": t["chapter"]} for t in optional],
    }
