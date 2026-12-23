import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from quiz import build_quiz_prompt, generate_quiz, parse_quiz  # noqa: E402

GOOD = {
    "question": "Which enzyme joins DNA fragments?",
    "options": ["Ligase", "Helicase", "Primase", "Topoisomerase"],
    "answer": 0,
    "explanation": "DNA ligase seals nicks.",
}


def reply(*questions):
    return json.dumps({"questions": list(questions)})


def test_parse_keeps_valid_question():
    assert parse_quiz(reply(GOOD), 5) == [GOOD]


@pytest.mark.parametrize(
    "answer, expected",
    [(2, 2), ("C", 2), ("(b)", 1), ("3", 3)],
)
def test_parse_accepts_answer_formats(answer, expected):
    assert parse_quiz(reply(dict(GOOD, answer=answer)), 5)[0]["answer"] == expected


def test_parse_strips_option_letters():
    q = dict(GOOD, options=["A) Ligase", "(B) Helicase", "c. Primase", "D: Topoisomerase"])
    assert parse_quiz(reply(q), 5)[0]["options"] == ["Ligase", "Helicase", "Primase", "Topoisomerase"]


@pytest.mark.parametrize(
    "bad",
    [
        dict(GOOD, options=["a", "b", "c"]),  # 3 options
        dict(GOOD, options=["a", "b", "c", "A"]),  # duplicate
        dict(GOOD, options=["a", "b", "", "d"]),  # empty
        dict(GOOD, answer=4),
        dict(GOOD, answer="E"),
        dict(GOOD, answer="AB"),
        dict(GOOD, answer=True),
        dict(GOOD, question=""),
        "not a dict",
    ],
)
def test_parse_drops_malformed_questions(bad):
    assert parse_quiz(reply(bad, GOOD), 5) == [GOOD]


def test_parse_respects_limit():
    assert len(parse_quiz(reply(GOOD, GOOD, GOOD), 2)) == 2


def test_prompt_lists_topics_and_examples():
    topics = [{"topic": "Transcription", "chapter": "Molecular Basis of Inheritance"}]
    prompt = build_quiz_prompt(topics, ["Define a transcription unit."], 4)
    assert "Write 4 multiple-choice" in prompt
    assert "Transcription (Molecular Basis of Inheritance)" in prompt
    assert "Define a transcription unit." in prompt


class FakeClient:
    def __init__(self, content):
        self.kwargs = None
        self.content = content
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.kwargs = kwargs
        msg = SimpleNamespace(content=self.content)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def test_generate_quiz_calls_model_in_json_mode():
    client = FakeClient(reply(GOOD))
    topics = [{"topic": "Transcription", "chapter": "Molecular Basis of Inheritance"}]
    assert generate_quiz(client, "openai/gpt-oss-20b", topics, [], 3) == [GOOD]
    assert client.kwargs["response_format"] == {"type": "json_object"}
    assert client.kwargs["reasoning_effort"] == "low"


def test_generate_quiz_raises_when_nothing_usable():
    with pytest.raises(ValueError):
        generate_quiz(FakeClient(reply({"question": "?"})), "m", [], [], 3)
