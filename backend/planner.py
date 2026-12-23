"""Topic analysis and schedule building.

Three signals decide how important each curriculum topic is:

1. Past questions: each PYQ paper is split into questions, and each question
   is matched to its topics (questions.py). A topic asked in every paper
   ranks high. This is what the "asked in 4 of 5 papers" line shows.
2. Keyword frequency in the PYQ papers and the textbook.
3. A Groq model's relevance score per PYQ paper (only when GROQ_API_KEY is set).

All of them are cached under backend/cache/ so the slow parts (extracting the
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
from collections import defaultdict

from questions import QUESTIONS_VERSION, build_question_bank, topic_stats
from utils import fingerprint, list_documents, read_document

log = logging.getLogger(__name__)

PROMPT_VERSION = "2"
KEYWORD_VERSION = "2"
DEFAULT_HOURS_PER_DAY = 4.0

# Self-rating per chapter: how it changes priority and the time a topic gets.
RATING_PRIORITY = {"strong": 0.5, "okay": 1.0, "weak": 1.5}
RATING_HOURS = {"strong": 0.6, "okay": 1.0, "weak": 1.4}
RATINGS = tuple(RATING_PRIORITY)

# --------------------------------------------------------------------------
# Curriculum
# --------------------------------------------------------------------------


def _same_name(name):
    return name.replace("\u2019", "'").strip().lower()


def load_curriculum(path, subject="biology"):
    """Return a flat list of topics: {id, chapter, topic, keywords}, in syllabus order.

    Extra search terms come from topic_keywords.json next to the curriculum
    file, when it exists.
    """
    with open(path, "r", encoding="utf-8") as f:
        chapters = json.load(f).get(subject, {})
    extra = {}
    kw_path = keywords_path(path)
    if os.path.exists(kw_path):
        with open(kw_path, "r", encoding="utf-8") as f:
            extra = {_same_name(k): v for k, v in json.load(f).get(subject, {}).items()}
    topics = []
    for chapter, subtopics in chapters.items():
        for name in subtopics:
            topics.append(
                {
                    "id": len(topics) + 1,
                    "chapter": chapter,
                    "topic": name,
                    "keywords": list(extra.get(_same_name(name), [])),
                }
            )
    return topics


def keywords_path(curriculum_path):
    return os.path.join(os.path.dirname(curriculum_path), "topic_keywords.json")


def search_terms(topic):
    """Everything that counts as a mention of a topic: its name parts and keywords."""
    return list(dict.fromkeys(topic_terms(topic["topic"]) + topic.get("keywords", [])))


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
        terms = search_terms(t)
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


def question_scores(stats, n_papers):
    """Score each topic 0..5 from how many past papers ask about it, and how often.

    Being asked in every paper matters more than many questions in one.
    """
    if not stats or not n_papers:
        return defaultdict(float)
    max_q = max(s["questions"] for s in stats.values()) or 1
    scores = defaultdict(float)
    for tid, s in stats.items():
        scores[tid] = 5 * (0.6 * s["papers"] / n_papers + 0.4 * s["questions"] / max_q)
    return scores


class TopicAnalyzer:
    def __init__(self, config, groq_client=None):
        self.config = config
        self.client = groq_client
        self.topics = load_curriculum(config.CURRICULUM_FILE_PATH)
        self._lock = threading.Lock()
        self._texts = {}  # {path: (mtime, text)}, read on first cache miss

    @property
    def ai_enabled(self):
        return self.client is not None

    def _documents(self):
        """{path: text} for every readable file; re-reads files that changed."""
        docs = {}
        for path in list_documents(self.config.PYQS_DIR) + list_documents(self.config.TEXTBOOKS_DIR):
            mtime = os.path.getmtime(path)
            cached = self._texts.get(path)
            if cached is None or cached[0] != mtime:
                log.info("Reading %s", os.path.basename(path))
                text = read_document(path)
                if not text.strip():
                    log.warning(
                        "No text in %s (scanned image PDFs need OCR first)", os.path.basename(path)
                    )
                self._texts[path] = cached = (mtime, text)
            if cached[1].strip():
                docs[path] = cached[1]
        return docs

    def _curriculum_files(self):
        files = [self.config.CURRICULUM_FILE_PATH]
        kw = keywords_path(self.config.CURRICULUM_FILE_PATH)
        if os.path.exists(kw):
            files.append(kw)
        return files

    def _question_bank(self, pyq_paths):
        cache_path = os.path.join(self.config.CACHE_DIR, "questions.json")
        key = fingerprint(pyq_paths + self._curriculum_files(), QUESTIONS_VERSION)
        cached = _read_json(cache_path)
        if cached.get("key") == key:
            return cached["bank"]
        docs = self._documents()
        bank = build_question_bank(
            {p: docs[p] for p in pyq_paths if p in docs}, self.topics, search_terms
        )
        _write_json(cache_path, {"key": key, "bank": bank})
        return bank

    def question_bank(self):
        """All past-paper questions, each tagged with the topic ids it covers."""
        with self._lock:
            return self._question_bank(list_documents(self.config.PYQS_DIR))

    def _keyword_scores(self, pyq_paths, book_paths):
        cache_path = os.path.join(self.config.CACHE_DIR, "keyword_scores.json")
        key = fingerprint(
            pyq_paths + book_paths + self._curriculum_files(), KEYWORD_VERSION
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
            stats = topic_stats(self._question_bank(pyq_paths))

        asked = question_scores(stats, len(pyq_paths))
        if ai:
            combined = {
                t["id"]: 0.6 * ai[t["id"]] + 0.25 * asked[t["id"]] + 0.15 * kw.get(t["id"], 0)
                for t in self.topics
            }
            source = "ai" if not failed else "ai-partial"
        else:
            combined = {
                t["id"]: 0.65 * asked[t["id"]] + 0.35 * kw.get(t["id"], 0) for t in self.topics
            }
            source = "keywords"

        ranked = [
            dict(
                t,
                score=round(combined.get(t["id"], 0), 2),
                asked=stats.get(t["id"], {"questions": 0, "papers": 0}),
            )
            for t in self.topics
        ]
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


LOOKAHEAD = 3  # how far ahead (same chapter only) to look for a topic that fits
MIN_PIECE_HOURS = 0.25  # never leave a sliver smaller than this for another day


def _pack_days(sessions, hours_per_day):
    """Fill days in order, each with about `hours_per_day` of study.

    Each day first takes whole topics that fit, possibly a short one from a
    few places ahead in the same chapter. If a useful gap is left, the next
    topic is started and finished the next day ("part 1 of 2"). Topics longer
    than a day are spread over several days the same way. Chapters stay in
    syllabus order.
    """
    min_gap = max(0.5, min(0.75, hours_per_day / 4))
    queue = [dict(s) for s in sessions]
    days = []
    while queue:
        day, used = [], 0.0
        while queue:
            gap = hours_per_day - used
            chapter = queue[0]["chapter"]
            fits = next(
                (
                    k
                    for k in range(min(LOOKAHEAD, len(queue)))
                    if queue[k]["chapter"] == chapter and queue[k]["hours"] <= gap * 1.1
                ),
                None,
            )
            if fits is not None:
                used += queue[fits]["hours"]
                day.append(queue.pop(fits))
                continue
            if gap >= min_gap or not day:
                head = queue[0]
                if head["hours"] - gap < MIN_PIECE_HOURS:
                    day.append(queue.pop(0))  # small overrun beats a tiny leftover
                else:
                    day.append(dict(head, hours=gap))
                    head["hours"] -= gap
            break
        days.append(day)

    # Number the pieces of each topic: "(part 1 of 3)".
    pieces = {}
    for day in days:
        for item in day:
            pieces.setdefault(item["topicId"], []).append(item)
    for items in pieces.values():
        for n, item in enumerate(items, start=1):
            item["part"], item["parts"] = n, len(items)
            item["hours"] = round(item["hours"], 1)
            if len(items) > 1:
                item["text"] = f"{item['text']} (part {n} of {len(items)})"
    return days


def _item(text, kind, hours, chapter=None, priority=None, topic_id=None):
    return {
        "text": text,
        "kind": kind,  # topic | revision | mock
        "hours": round(hours, 1),
        "chapter": chapter,
        "priority": priority,
        "topicId": topic_id,
        "part": 1,
        "parts": 1,
    }


def build_schedule(
    ranked,
    days,
    target_score,
    hours_per_day=DEFAULT_HOURS_PER_DAY,
    ratings=None,
    completed=None,
):
    """Make a day-by-day plan.

    ranked         topics with exam-importance `score`, most important first
    hours_per_day  study time per day; a topic takes 1-2 hours by importance
    ratings        {chapter: "strong" | "okay" | "weak"}: weak chapters move up
                   and get more time, strong ones move down and get less
    completed      topic ids already studied (used when rescheduling); they
                   are not studied again, but their chapters are still revised

    - Coverage grows with the target score: topics are taken in order of
      priority until they cover enough of the total weight (90%+ means
      everything) or the study time runs out. The rest is `optional`.
    - About a fifth of the days at the end are revision, with a full mock
      test on the last day when there are 5 or more days. If the topics need
      fewer days than that leaves, the spare days become extra revision.
    - Study days follow syllabus order, so related topics stay together.
    """
    if days < 1:
        raise ValueError("days must be at least 1")
    if hours_per_day <= 0:
        raise ValueError("hours_per_day must be positive")
    ratings = ratings or {}
    completed = set(completed or ())

    def rating(t):
        return ratings.get(t["chapter"], "okay")

    by_priority = sorted(
        (dict(t, adj=t["score"] * RATING_PRIORITY[rating(t)]) for t in ranked),
        key=lambda t: t["adj"],
        reverse=True,
    )
    labels = _priority_labels(by_priority)

    def topic_hours(t):
        return (1 + t["score"] / 5) * RATING_HOURS[rating(t)]

    base_revision = 0 if days <= 2 else max(1, round(days * 0.2))
    max_study_days = days - base_revision
    capacity = max_study_days * hours_per_day

    # 1. Choose topics
    weight = {t["id"]: t["adj"] + 0.5 for t in by_priority}  # floor so 0-score topics count
    total = sum(weight.values()) or 1
    coverage = 1.0 if target_score >= 90 else min(1.0, target_score / 100 + 0.15)
    share = sum(weight[i] for i in completed if i in weight) / total
    selected, used = [], 0.0
    for t in by_priority:
        if t["id"] in completed:
            continue
        if share >= coverage or max_study_days == 0:
            break
        h = topic_hours(t)
        if selected and used + h > capacity:
            break
        selected.append(t)
        used += h
        share += weight[t["id"]] / total
    def make_sessions(chosen_topics):
        # unrounded hours: the packer splits and rounds them
        return [
            dict(
                _item(t["topic"], "topic", 0, t["chapter"], labels[t["id"]], t["id"]),
                hours=topic_hours(t),
                asked=t.get("asked"),  # {"questions", "papers"} in past papers
            )
            for t in sorted(chosen_topics, key=lambda t: t["id"])
        ]

    # 2. Study days, in syllabus order. If they need more days than there
    # are, drop the lowest-priority topic until they fit.
    groups = _pack_days(make_sessions(selected), hours_per_day)
    while len(groups) > max_study_days and selected:
        selected.pop()  # selected is in priority order
        groups = _pack_days(make_sessions(selected), hours_per_day)
    study_days = len(groups)

    chosen = {t["id"] for t in selected}
    optional = [t for t in by_priority if t["id"] not in chosen and t["id"] not in completed]
    revision_days = days - study_days
    mock_day = days >= 5 and revision_days > 0
    schedule = [{"type": "study", "items": g} for g in groups]

    # 3. Revision days: chapters studied (now or before), most important first
    chapter_weight = {}
    for t in by_priority:
        if t["id"] in chosen or t["id"] in completed:
            chapter_weight[t["chapter"]] = chapter_weight.get(t["chapter"], 0) + t["adj"] + 0.5
    chapters = sorted(chapter_weight, key=chapter_weight.get, reverse=True)
    plain_revision = revision_days - (1 if mock_day else 0)
    if plain_revision > 0:
        if not chapters:  # nothing studied yet and no time to study: revise the top chapters
            chapters = list(dict.fromkeys(t["chapter"] for t in by_priority))
        per_day = math.ceil(len(chapters) / plain_revision)
        for d in range(plain_revision):
            start = d * per_day
            picked = list(dict.fromkeys(chapters[(start + k) % len(chapters)] for k in range(per_day)))
            verb = "Revise" if (start // len(chapters)) % 2 == 0 else "Solve PYQs on"
            hours = hours_per_day / len(picked)
            items = [_item(f"{verb} {c}", "revision", hours, c) for c in picked]
            schedule.append({"type": "revision", "items": items})
    if mock_day:
        schedule.append(
            {
                "type": "mock",
                "items": [
                    _item("Full mock test: one timed past paper", "mock", 3.0),
                    _item("Review mistakes and weak topics", "mock", max(0.5, hours_per_day - 3)),
                ],
            }
        )

    for n, day in enumerate(schedule, start=1):
        day["day"] = n
        day["hours"] = round(sum(i["hours"] for i in day["items"]), 1)
        day["topics"] = [i["text"] for i in day["items"]]  # simple form, as before

    return {
        "schedule": schedule,
        "optional": [{"topic": t["topic"], "chapter": t["chapter"]} for t in optional],
    }
