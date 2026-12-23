import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from config import Config  # noqa: E402
from planner import load_curriculum  # noqa: E402


BANK = {
    "papers": [{"file": "a.pdf", "label": "Paper A"}, {"file": "b.pdf", "label": "Paper B"}],
    "questions": [
        {"paper": "Paper A", "number": 3, "text": "Define a transcription unit.", "topics": [33]},
        {"paper": "Paper B", "number": 7, "text": "Explain splicing and capping.", "topics": [33, 35]},
        {"paper": "Paper B", "number": 9, "text": "What is a codon?", "topics": [34]},
    ],
}

QUIZ_REPLY = json.dumps(
    {
        "questions": [
            {
                "question": "Which enzyme transcribes mRNA in eukaryotes?",
                "options": ["RNA polymerase II", "RNA polymerase I", "DNA polymerase", "Primase"],
                "answer": 0,
                "explanation": "RNA pol II makes hnRNA.",
            }
        ]
    }
)


class FakeGroq:
    def __init__(self, content=QUIZ_REPLY, fail=False):
        self.calls = 0
        self.content, self.fail = content, fail
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("rate limited")
        msg = SimpleNamespace(content=self.content)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class StubAnalyzer:
    def __init__(self, client=None):
        self.client = client
        self.topics = load_curriculum(Config.CURRICULUM_FILE_PATH)

    @property
    def ai_enabled(self):
        return self.client is not None

    def analyze(self):
        ranked = [dict(t, score=1.0, asked={"questions": 0, "papers": 0}) for t in self.topics]
        return ranked, {"source": "keywords", "model": None, "papers": 0, "failedPapers": []}

    def question_bank(self):
        return BANK


def make_client(groq=None):
    app = create_app(Config, analyzer=StubAnalyzer(groq))
    app.testing = True
    return app.test_client()


@pytest.fixture
def client():
    return make_client()


def post(client, **body):
    return client.post("/api/generate-schedule", json=body)


def test_generates_schedule(client):
    res = post(client, subject="Biology", preparationDays=10, targetScore=80)
    assert res.status_code == 200
    data = res.get_json()
    assert len(data["schedule"]) == 10
    assert data["analysis"]["source"] == "keywords"
    assert len(data["priorities"]) == 10


def test_accepts_numeric_strings(client):
    assert post(client, subject="biology", preparationDays="5", targetScore="70").status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"subject": "Physics", "preparationDays": 5, "targetScore": 50},
        {"subject": "Biology", "preparationDays": 0, "targetScore": 50},
        {"subject": "Biology", "preparationDays": 366, "targetScore": 50},
        {"subject": "Biology", "preparationDays": 2.5, "targetScore": 50},
        {"subject": "Biology", "preparationDays": "ten", "targetScore": 50},
        {"subject": "Biology", "preparationDays": True, "targetScore": 50},
        {"subject": "Biology", "preparationDays": 5, "targetScore": 101},
        {"subject": "Biology", "preparationDays": 5},
    ],
)
def test_rejects_bad_input(client, body):
    res = post(client, **body)
    assert res.status_code == 400
    assert res.get_json()["message"]


def test_accepts_phase1_options(client):
    res = post(
        client,
        subject="Biology",
        preparationDays=12,
        targetScore=90,
        hoursPerDay=2.5,
        chapterRatings={"Evolution": "weak", "Ecosystem": "strong"},
        completedTopicIds=[1, 2, 3],
    )
    assert res.status_code == 200
    data = res.get_json()
    assert data["hoursPerDay"] == 2.5
    assert data["completedTopics"] == 3
    ids = {i["topicId"] for d in data["schedule"] for i in d["items"] if i["kind"] == "topic"}
    assert not ids & {1, 2, 3}


@pytest.mark.parametrize(
    "extra",
    [
        {"hoursPerDay": 0},
        {"hoursPerDay": 20},
        {"hoursPerDay": "lots"},
        {"chapterRatings": {"Astrology": "weak"}},
        {"chapterRatings": {"Evolution": "meh"}},
        {"chapterRatings": ["Evolution"]},
        {"completedTopicIds": [9999]},
        {"completedTopicIds": ["1"]},
        {"completedTopicIds": "1,2"},
    ],
)
def test_rejects_bad_phase1_options(client, extra):
    res = post(client, subject="Biology", preparationDays=10, targetScore=80, **extra)
    assert res.status_code == 400


def test_health_lists_chapters(client):
    data = client.get("/api/health").get_json()
    assert "Evolution" in data["chapters"]
    assert data["ratings"] == ["strong", "okay", "weak"]


def test_rejects_non_json(client):
    res = client.post("/api/generate-schedule", data="nope", content_type="text/plain")
    assert res.status_code == 400


def test_health(client):
    data = client.get("/api/health").get_json()
    assert data["status"] == "ok"
    assert data["aiEnabled"] is False


def test_serves_frontend(client):
    res = client.get("/")
    assert res.status_code == 200
    assert b"Smart Study Planner" in res.data
    assert client.get("/script.js").status_code == 200


def test_does_not_serve_files_outside_frontend(client):
    assert client.get("/../backend/config.py").status_code == 404


# ---- past questions and quizzes ------------------------------------------------


def test_topic_questions(client):
    data = client.get("/api/topics/33/questions").get_json()
    assert data["topic"] == "Transcription"
    assert [q["number"] for q in data["questions"]] == [3, 7]
    assert data["papers"] == 2 and data["totalPapers"] == 2
    assert data["questions"][1]["alsoAbout"] == ["Translation"]


def test_topic_questions_unknown_topic(client):
    assert client.get("/api/topics/999/questions").status_code == 404


def test_quiz_without_ai_returns_past_questions(client):
    data = client.post("/api/quiz", json={"topicIds": [33, 34]}).get_json()
    assert data["mode"] == "past"
    assert "GROQ_API_KEY" in data["notice"]
    assert [q["number"] for q in data["pastQuestions"]] == [3, 7, 9]


def test_quiz_with_ai():
    groq = FakeGroq()
    data = make_client(groq).post("/api/quiz", json={"topicIds": [33], "count": 3}).get_json()
    assert data["mode"] == "ai"
    assert data["questions"][0]["options"][0] == "RNA polymerase II"
    assert groq.calls == 1


def test_quiz_falls_back_when_ai_fails():
    data = make_client(FakeGroq(fail=True)).post("/api/quiz", json={"topicIds": [33]}).get_json()
    assert data["mode"] == "past"
    assert data["pastQuestions"]


@pytest.mark.parametrize(
    "body",
    [{}, {"topicIds": []}, {"topicIds": [999]}, {"topicIds": list(range(1, 10))}, {"topicIds": [1], "count": 50}],
)
def test_quiz_rejects_bad_input(client, body):
    assert client.post("/api/quiz", json=body).status_code == 400


def test_schedule_items_carry_past_paper_stats(client):
    data = post(client, subject="Biology", preparationDays=5, targetScore=90).get_json()
    item = next(i for d in data["schedule"] for i in d["items"] if i["kind"] == "topic")
    assert item["asked"] == {"questions": 0, "papers": 0}
    assert data["priorities"][0]["asked"] is not None
