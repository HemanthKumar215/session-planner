import os
import sys

import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)

from planner import load_curriculum, search_terms  # noqa: E402
from questions import (  # noqa: E402
    TopicMatcher,
    build_question_bank,
    paper_label,
    readable_lines,
    split_questions,
    topic_stats,
)
from utils import list_documents, read_document  # noqa: E402

CURRICULUM = os.path.join(BACKEND, "data", "biology_curriculum.json")
PYQS = os.path.join(BACKEND, "data", "pyqs")


@pytest.fixture(scope="module")
def topics():
    return load_curriculum(CURRICULUM)


def name_to_id(topics, prefix):
    return next(t["id"] for t in topics if t["topic"].startswith(prefix))


# ---- cleaning and splitting ---------------------------------------------------


def test_readable_lines_strip_marks_and_hindi():
    text = "\n".join(
        [
            "narjmWu ��Z-n� H$moS>",
            "(i) What did the doctor inject and why ? 1 2 1",
            "Mention the schedule to be followed.     3",
            "17. AmnH ? AnZo",
            "AWdm",
            "(C) gyAa (D) Myhm",
            "(C) agm`Z- (D)",
            "(C) Castor (D) Coconut Rubber",
            "Zht hj &",
            "Name the enzyme in mRNA processing.",
            "20.  2",
        ]
    )
    assert readable_lines(text) == [
        "(i) What did the doctor inject and why ?",
        "Mention the schedule to be followed.",
        "(C) Castor (D) Coconut Rubber",
        "Name the enzyme in mRNA processing.",
        "20.",
    ]


def test_split_questions_follows_numbering():
    text = "\n".join(
        [
            "General Instructions : answer all questions.",
            "1. Which bond joins nucleotides ?",
            "(A) Hydrogen (B) Phosphodiester",
            "2. India has 2.4 per cent of land and",
            "8. 1 per cent of species diversity. Explain.",  # not question 8
            "For Questions number 3 to 4, two statements are given.",
            "3.",
            "Explain double fertilization.",
            "3 sub-questions with internal choice in one sub-question.",
            "5. Define apomixis.",  # 4 is missing in the paper
        ]
    )
    qs = split_questions(text)
    assert [q["number"] for q in qs] == [1, 2, 3, 5]
    assert qs[0]["text"] == "Which bond joins nucleotides ?\n(A) Hydrogen (B) Phosphodiester"
    assert "8. 1 per cent" in qs[1]["text"]
    assert "For Questions" not in qs[1]["text"]
    assert qs[2]["text"] == "Explain double fertilization."


def test_paper_label_uses_cbse_code():
    assert paper_label("57/1/2-11 1 P.T.O.\n...", "x/2 (1).pdf") == "Paper 57/1/2"
    assert paper_label("no code here", "x/2023 board.pdf") == "2023 board"


# ---- matching -------------------------------------------------------------------


def test_matcher_finds_topics_from_keywords(topics):
    m = TopicMatcher(topics, search_terms)
    assert m.match("Explain the mode of action of contraceptive pills.") == [
        name_to_id(topics, "Population Explosion")
    ]
    assert m.match("Show the action of EcoRI on a DNA polynucleotide.")[0] == name_to_id(
        topics, "Tools of Recombinant"
    )
    assert m.match("Describe the climate of Mars.") == []


def test_matcher_acronyms_are_case_sensitive(topics):
    m = TopicMatcher(topics, search_terms)
    assert name_to_id(topics, "AIDS") not in m.match("First aids for a snake bite.")


def test_matcher_keeps_at_most_two_close_topics(topics):
    m = TopicMatcher(topics, search_terms)
    found = m.match(
        "Compare spermatogenesis and oogenesis. Describe the menstrual cycle and ovulation."
    )
    assert 1 <= len(found) <= 2


def test_topic_stats_counts_papers_and_questions():
    bank = {
        "questions": [
            {"paper": "P1", "topics": [1, 2]},
            {"paper": "P1", "topics": [1]},
            {"paper": "P2", "topics": [1]},
        ]
    }
    assert topic_stats(bank) == {
        1: {"questions": 3, "papers": 2},
        2: {"questions": 1, "papers": 1},
    }


# ---- the real papers in data/pyqs ----------------------------------------------


@pytest.mark.skipif(not list_documents(PYQS), reason="no PYQ papers in data/pyqs")
def test_real_papers_split_and_match(topics):
    docs = {p: read_document(p) for p in list_documents(PYQS)}
    bank = build_question_bank(docs, topics, search_terms)
    for paper in bank["papers"]:
        count = sum(q["paper"] == paper["label"] for q in bank["questions"])
        assert count >= 30, f"{paper['label']}: only {count} questions"
    matched = sum(bool(q["topics"]) for q in bank["questions"])
    assert matched / len(bank["questions"]) > 0.9
