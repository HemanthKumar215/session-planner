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
def test_schedule_has_exactly_the_requested_days(ranked, days, target):
    plan = build_schedule(ranked, days, target)
    schedule = plan["schedule"]
    assert [d["day"] for d in schedule] == list(range(1, days + 1))
    for d in schedule:
        assert d["topics"], f"day {d['day']} is empty"
        assert d["type"] in {"study", "revision", "mock"}


def test_high_target_covers_whole_syllabus_when_there_is_time(ranked, topics):
    plan = build_schedule(ranked, 60, 95)
    studied = {i["text"] for d in plan["schedule"] if d["type"] == "study" for i in d["items"]}
    assert {t["topic"] for t in topics} <= studied
    assert plan["optional"] == []


def test_low_target_skips_least_important_topics(ranked):
    plan = build_schedule(ranked, 60, 40)
    skipped = {t["topic"] for t in plan["optional"]}
    assert skipped
    assert ranked[0]["topic"] not in skipped  # the top topic is always kept
    assert ranked[-1]["topic"] in skipped


def test_short_plans_respect_daily_capacity(ranked):
    plan = build_schedule(ranked, 2, 100)
    for d in plan["schedule"]:
        assert len(d["items"]) <= 4
    # what does not fit is reported, not silently dropped
    assert len(plan["optional"]) == len(ranked) - 8


def test_last_day_is_a_mock_test_and_revision_comes_before_it(ranked):
    types = [d["type"] for d in build_schedule(ranked, 20, 80)["schedule"]]
    assert types[-1] == "mock"
    first_revision = types.index("revision")
    assert all(t == "study" for t in types[:first_revision])
    assert all(t in ("revision", "mock") for t in types[first_revision:])


def test_study_days_follow_syllabus_order(ranked, topics):
    order = {t["topic"]: t["id"] for t in topics}
    plan = build_schedule(ranked, 40, 100)
    seen = [order[i["text"]] for d in plan["schedule"] for i in d["items"] if i["text"] in order]
    assert seen == sorted(seen)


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
