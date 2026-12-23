import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from config import Config  # noqa: E402
from planner import load_curriculum  # noqa: E402


class StubAnalyzer:
    ai_enabled = False

    def __init__(self):
        self.topics = load_curriculum(Config.CURRICULUM_FILE_PATH)

    def analyze(self):
        ranked = [dict(t, score=1.0) for t in self.topics]
        return ranked, {"source": "keywords", "model": None, "papers": 0, "failedPapers": []}


@pytest.fixture
def client():
    app = create_app(Config, analyzer=StubAnalyzer())
    app.testing = True
    return app.test_client()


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
