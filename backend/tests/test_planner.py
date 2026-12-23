import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from planner import (  # noqa: E402
    TopicAnalyzer,
    build_schedule,
    english_lines,
    keyword_scores,
    load_curriculum,
    parse_topic_scores,
    topic_terms,
)

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CURRICULUM = os.path.join(BACKEND, "data", "biology_curriculum.json")


@pytest.fixture(scope="module")
def topics():
    return load_curriculum(CURRICULUM)


@pytest.fixture
def ranked(topics):
    # Deterministic fake scores: earlier topics score higher.
    n = len(topics)
    return sorted(
        (dict(t, score=round(5 * (n - t["id"]) / n, 2)) for t in topics),
        key=lambda t: t["score"],
        reverse=True,
    )


# ---- schedule -------------------------------------------------------------


@pytest.mark.parametrize("days", [1, 2, 3, 5, 7, 30, 89, 200, 365])
@pytest.mark.parametrize("target", [1, 50, 75, 90, 100])
@pytest.mark.parametrize("hours", [0.5, 4, 12])
def test_schedule_has_exactly_the_requested_days(ranked, days, target, hours):
    plan = build_schedule(ranked, days, target, hours_per_day=hours)
    schedule = plan["schedule"]
    assert [d["day"] for d in schedule] == list(range(1, days + 1))
    for d in schedule:
        assert d["topics"], f"day {d['day']} is empty"
        assert d["type"] in {"study", "revision", "mock"}


def test_high_target_covers_whole_syllabus_when_there_is_time(ranked, topics):
    plan = build_schedule(ranked, 60, 95)
    studied = {i["topicId"] for d in plan["schedule"] if d["type"] == "study" for i in d["items"]}
    assert {t["id"] for t in topics} == studied
    assert plan["optional"] == []


def test_low_target_skips_least_important_topics(ranked):
    plan = build_schedule(ranked, 60, 40)
    skipped = {t["topic"] for t in plan["optional"]}
    assert skipped
    assert ranked[0]["topic"] not in skipped  # the top topic is always kept
    assert ranked[-1]["topic"] in skipped


def study_items(plan):
    return [i for d in plan["schedule"] for i in d["items"] if i["kind"] == "topic"]


@pytest.mark.parametrize("hours", [1, 2.5, 4, 8])
def test_study_days_fit_the_daily_hours(ranked, hours):
    plan = build_schedule(ranked, 10, 100, hours_per_day=hours)
    for d in plan["schedule"]:
        if d["type"] == "study" and len(d["items"]) > 1:
            assert d["hours"] <= hours * 1.25 + 0.1  # a single long topic may still overrun
    # what does not fit is reported, not silently dropped
    assert len({i["topicId"] for i in study_items(plan)}) + len(plan["optional"]) == len(ranked)


def test_more_hours_cover_more_topics(ranked):
    few = build_schedule(ranked, 10, 100, hours_per_day=1)
    many = build_schedule(ranked, 10, 100, hours_per_day=6)
    assert len(study_items(many)) > len(study_items(few))


def test_spare_days_become_revision(ranked):
    plan = build_schedule(ranked, 100, 100, hours_per_day=8)
    types = [d["type"] for d in plan["schedule"]]
    assert len(types) == 100
    assert types.count("revision") > 20  # more than the usual fifth
    assert plan["optional"] == []


def _count(plan, chapter):
    return sum(i["chapter"] == chapter for i in study_items(plan))


def test_weak_chapters_move_up_when_time_is_short(ranked):
    chapter = "Evolution"  # mid-ranked in the fake ranking
    base = build_schedule(ranked, 6, 60, hours_per_day=8)
    weak = build_schedule(ranked, 6, 60, hours_per_day=8, ratings={chapter: "weak"})
    assert _count(weak, chapter) > _count(base, chapter)


def test_strong_chapters_move_down_when_time_is_short(ranked):
    chapter = ranked[0]["chapter"]
    base = build_schedule(ranked, 6, 60, hours_per_day=8)
    strong = build_schedule(ranked, 6, 60, hours_per_day=8, ratings={chapter: "strong"})
    assert _count(strong, chapter) < _count(base, chapter)


def test_ratings_change_time_per_topic(ranked):
    top = ranked[0]
    def hours(rating):
        plan = build_schedule(ranked, 90, 100, ratings={top["chapter"]: rating})
        return next(i["hours"] for i in study_items(plan) if i["topicId"] == top["id"])
    assert hours("strong") < hours("okay") < hours("weak")


def test_completed_topics_are_not_studied_again(ranked):
    done = {t["id"] for t in ranked[:30]}
    plan = build_schedule(ranked, 20, 100, completed=done)
    ids = {i["topicId"] for i in study_items(plan)}
    assert not ids & done
    assert not {t["topic"] for t in plan["optional"]} & {t["topic"] for t in ranked[:30]}
    # but their chapters still get revised
    revised = {i["chapter"] for d in plan["schedule"] for i in d["items"] if i["kind"] == "revision"}
    assert ranked[0]["chapter"] in revised


@pytest.mark.parametrize("days", [1, 3, 9])
def test_everything_completed_gives_revision_only(ranked, days):
    plan = build_schedule(ranked, days, 100, completed={t["id"] for t in ranked})
    assert len(plan["schedule"]) == days
    assert all(d["type"] in ("revision", "mock") for d in plan["schedule"])
    assert all(d["items"] for d in plan["schedule"])


def test_last_day_is_a_mock_test_and_revision_comes_before_it(ranked):
    types = [d["type"] for d in build_schedule(ranked, 20, 80)["schedule"]]
    assert types[-1] == "mock"
    first_revision = types.index("revision")
    assert all(t == "study" for t in types[:first_revision])
    assert all(t in ("revision", "mock") for t in types[first_revision:])


@pytest.mark.parametrize("hours", [1, 3, 4, 7])
def test_study_days_follow_syllabus_order(ranked, topics, hours):
    chapter_order = {c: n for n, c in enumerate(dict.fromkeys(t["chapter"] for t in topics))}
    id_order = {t["id"]: t["id"] for t in topics}
    plan = build_schedule(ranked, 60, 100, hours_per_day=hours)
    items = study_items(plan)
    chapters_seen = [chapter_order[i["chapter"]] for i in items]
    assert chapters_seen == sorted(chapters_seen)  # chapters never go backwards
    # within a chapter a short topic may move up at most a couple of places
    for a, b in zip(items, items[1:]):
        if a["chapter"] == b["chapter"]:
            assert id_order[b["topicId"]] >= id_order[a["topicId"]] - 3


def test_short_topics_fill_the_gap_a_long_one_leaves(ranked):
    # 3 h a day with ~2 h topics: days should hold more than one topic sometimes
    plan = build_schedule(ranked, 20, 85, hours_per_day=3)
    study = [d for d in plan["schedule"] if d["type"] == "study"]
    assert any(len(d["items"]) > 1 for d in study)
    used = sum(d["hours"] for d in study) / len(study)
    assert used > 2.4  # most of the 3 hours get used


def test_topics_longer_than_a_day_are_split_into_parts(ranked):
    plan = build_schedule(ranked, 60, 100, hours_per_day=0.5)
    top = ranked[0]
    parts = [i for i in study_items(plan) if i["topicId"] == top["id"]]
    assert len(parts) > 1
    assert [p["part"] for p in parts] == list(range(1, len(parts) + 1))
    assert all(p["parts"] == len(parts) for p in parts)
    assert parts[0]["text"].endswith(f"(part 1 of {len(parts)})")
    for d in plan["schedule"]:
        if d["type"] == "study":
            assert d["hours"] <= 0.5 * 1.1 + 0.1


def test_rejects_zero_days(ranked):
    with pytest.raises(ValueError):
        build_schedule(ranked, 0, 50)


# ---- text and keyword scoring ----------------------------------------------


def test_english_lines_drops_garbled_hindi():
    text = "narjmWu ��Z-n� H$moS>\n7. Which of the following is true ?\n(A) Typhoid (B) Allergy\n{bIo� &"
    assert english_lines(text).splitlines() == [
        "7. Which of the following is true ?",
        "(A) Typhoid (B) Allergy",
    ]


def test_topic_terms_split_compound_topics():
    terms = topic_terms("Gametogenesis: Spermatogenesis and Oogenesis")
    assert {"Gametogenesis", "Spermatogenesis", "Oogenesis"} <= set(terms)
    assert "Types" not in topic_terms("Pollination: Types, Agencies, and Examples")


def test_keyword_scores_rank_mentioned_topics_higher(topics):
    pyq = ["Explain double fertilization. Describe double fertilisation in angiosperms. Double fertilization."]
    scores = keyword_scores(topics, pyq, ["Some textbook text."])
    by_name = {t["topic"]: scores[t["id"]] for t in topics}
    assert by_name["Double Fertilization"] == max(scores.values())
    assert by_name["Ozone Depletion"] == 0


def test_acronyms_are_case_sensitive(topics):
    scores = keyword_scores(topics, ["The art of medicine, and first aids."], [""])
    by_name = {t["topic"]: scores[t["id"]] for t in topics}
    assert by_name["AIDS"] == 0


# ---- AI response parsing ---------------------------------------------------


def test_parse_topic_scores_keeps_only_valid_entries():
    content = json.dumps(
        {"topics": [{"id": 1, "score": 4}, {"id": 999, "score": 5}, {"id": "2", "score": 9},
                    {"id": 3}, "junk", {"id": 4, "score": "x"}]}
    )
    assert parse_topic_scores(content, {1, 2, 3, 4}) == {1: 4.0, 2: 5.0}


def test_parse_topic_scores_accepts_bare_list():
    assert parse_topic_scores('[{"id": 2, "score": 3}]', {2}) == {2: 3.0}


# ---- analyzer with a fake Groq client ---------------------------------------


class FakeGroq:
    def __init__(self, reply=None, fail=False):
        self.calls = []
        self.reply = reply or {"topics": [{"id": 5, "score": 5}]}
        self.fail = fail
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("rate limited")
        msg = SimpleNamespace(content=json.dumps(self.reply))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


@pytest.fixture
def tiny_config(tmp_path):
    pyqs = tmp_path / "pyqs"
    books = tmp_path / "books"
    pyqs.mkdir()
    books.mkdir()
    (pyqs / "paper1.txt").write_text("1. Explain the menstrual cycle in humans.\n", encoding="utf-8")
    (pyqs / "paper2.txt").write_text("2. What is the menstrual cycle? Describe it.\n", encoding="utf-8")
    (books / "book.txt").write_text("Chapter on reproduction.", encoding="utf-8")
    return SimpleNamespace(
        CURRICULUM_FILE_PATH=CURRICULUM,
        PYQS_DIR=str(pyqs),
        TEXTBOOKS_DIR=str(books),
        CACHE_DIR=str(tmp_path / "cache"),
        GROQ_MODEL="openai/gpt-oss-20b",
        AI_MAX_CHARS_PER_DOC=5000,
    )


def test_analyzer_uses_ai_scores_and_caches_them(tiny_config):
    client = FakeGroq()
    ranked, info = TopicAnalyzer(tiny_config, client).analyze()
    assert info["source"] == "ai"
    assert len(client.calls) == 2  # one per paper
    assert client.calls[0]["response_format"] == {"type": "json_object"}
    assert ranked[0]["id"] == 5

    # A second analyzer (e.g. after a restart) reads the cache: no API calls.
    again = FakeGroq()
    TopicAnalyzer(tiny_config, again).analyze()
    assert again.calls == []


def test_analyzer_falls_back_to_keywords_when_ai_fails(tiny_config):
    ranked, info = TopicAnalyzer(tiny_config, FakeGroq(fail=True)).analyze()
    assert info["source"] == "keywords"
    assert info["failedPapers"] == ["paper1.txt", "paper2.txt"]
    assert ranked[0]["topic"] == "Menstrual Cycle"


def test_analyzer_without_api_key(tiny_config):
    ranked, info = TopicAnalyzer(tiny_config, None).analyze()
    assert info == {"source": "keywords", "model": None, "papers": 2, "failedPapers": []}
    assert ranked[0]["topic"] == "Menstrual Cycle"
