"""Session Planner backend: a small Flask API that also serves the frontend.

Run:  python app.py   then open http://127.0.0.1:5000
"""

import logging
import threading

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

from config import Config
from planner import DEFAULT_HOURS_PER_DAY, RATINGS, TopicAnalyzer, build_schedule
from quiz import generate_quiz

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("pypdf").setLevel(logging.ERROR)  # noisy about odd PDF fonts
log = logging.getLogger("session-planner")

SUPPORTED_SUBJECTS = {"biology"}


def make_groq_client(config):
    if not config.GROQ_API_KEY:
        log.warning(
            "GROQ_API_KEY is not set: using keyword analysis only. "
            "Copy backend/.env.example to backend/.env to enable AI analysis."
        )
        return None
    from groq import Groq

    return Groq(api_key=config.GROQ_API_KEY, timeout=60, max_retries=2)


def _as_int(value, name, low, high):
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
        if not number.is_integer():
            raise ValueError
        number = int(number)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a whole number.") from None
    if not low <= number <= high:
        raise ValueError(f"{name} must be between {low} and {high}.")
    return number


def _as_hours(value):
    if value is None or value == "":
        return DEFAULT_HOURS_PER_DAY
    try:
        if isinstance(value, bool):
            raise ValueError
        hours = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Hours per day must be a number.") from None
    if not 0.5 <= hours <= 16:
        raise ValueError("Hours per day must be between 0.5 and 16.")
    return round(hours * 2) / 2  # half-hour steps


def _as_ratings(value, chapters):
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError("chapterRatings must be an object of chapter: rating.")
    ratings = {}
    for chapter, rating in value.items():
        if chapter not in chapters:
            raise ValueError(f"Unknown chapter: {chapter}")
        if rating not in RATINGS:
            raise ValueError(f"Rating must be one of: {', '.join(RATINGS)}.")
        ratings[chapter] = rating
    return ratings


def _as_topic_ids(value, valid_ids):
    if value in (None, ""):
        return set()
    if not isinstance(value, list) or len(value) > len(valid_ids):
        raise ValueError("completedTopicIds must be a list of topic ids.")
    ids = set()
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item not in valid_ids:
            raise ValueError("completedTopicIds contains an unknown topic id.")
        ids.add(item)
    return ids


def create_app(config=Config, analyzer=None):
    app = Flask(__name__, static_folder=None)
    # The page is served by this app, so CORS only matters if you open
    # frontend/index.html straight from disk.
    CORS(app, resources={r"/api/*": {"origins": "*"}})

    if analyzer is None:
        analyzer = TopicAnalyzer(config, make_groq_client(config))
    app.config["analyzer"] = analyzer

    @app.get("/")
    def index():
        return send_from_directory(config.FRONTEND_DIR, "index.html")

    @app.get("/<path:filename>")
    def frontend_file(filename):
        return send_from_directory(config.FRONTEND_DIR, filename)

    @app.get("/api/health")
    def health():
        return jsonify(
            status="ok",
            aiEnabled=analyzer.ai_enabled,
            model=config.GROQ_MODEL if analyzer.ai_enabled else None,
            subjects=sorted(s.title() for s in SUPPORTED_SUBJECTS),
            topics=len(analyzer.topics),
            chapters=list(dict.fromkeys(t["chapter"] for t in analyzer.topics)),
            ratings=list(RATINGS),
            maxDays=config.MAX_DAYS,
        )

    @app.post("/api/generate-schedule")
    def generate_schedule():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(message="Send a JSON body."), 400

        subject = str(data.get("subject", "")).strip()
        if subject.lower() not in SUPPORTED_SUBJECTS:
            return jsonify(message='Currently only "Biology" is supported.'), 400
        try:
            days = _as_int(data.get("preparationDays"), "Preparation days", 1, config.MAX_DAYS)
            target = _as_int(data.get("targetScore"), "Target score", 1, 100)
            hours = _as_hours(data.get("hoursPerDay"))
            chapters = {t["chapter"] for t in analyzer.topics}
            ratings = _as_ratings(data.get("chapterRatings"), chapters)
            completed = _as_topic_ids(
                data.get("completedTopicIds"), {t["id"] for t in analyzer.topics}
            )
        except ValueError as exc:
            return jsonify(message=str(exc)), 400

        try:
            ranked, info = analyzer.analyze()
        except Exception:
            log.exception("Topic analysis failed")
            return jsonify(message="Could not analyse the study material. See the server log."), 500

        plan = build_schedule(ranked, days, target, hours, ratings, completed)
        top = [
            {
                "id": t["id"],
                "topic": t["topic"],
                "chapter": t["chapter"],
                "score": t["score"],
                "asked": t.get("asked"),
            }
            for t in ranked[:10]
        ]
        return jsonify(
            schedule=plan["schedule"],
            optional=plan["optional"],
            priorities=top,
            analysis=info,
            hoursPerDay=hours,
            completedTopics=len(completed),
        )

    def _past_questions(topic_ids, limit=None):
        """Past questions on any of the topics; ones mainly about them first."""
        ids = set(topic_ids)
        matches = [q for q in analyzer.question_bank()["questions"] if ids & set(q["topics"])]
        matches.sort(key=lambda q: (q["topics"][0] not in ids, q["paper"], q["number"]))
        return matches[:limit] if limit else matches

    @app.get("/api/topics/<int:topic_id>/questions")
    def topic_questions(topic_id):
        topic = next((t for t in analyzer.topics if t["id"] == topic_id), None)
        if topic is None:
            return jsonify(message="Unknown topic."), 404
        names = {t["id"]: t["topic"] for t in analyzer.topics}
        questions = [
            {
                "paper": q["paper"],
                "number": q["number"],
                "text": q["text"],
                "alsoAbout": [names[i] for i in q["topics"] if i != topic_id],
            }
            for q in _past_questions([topic_id])
        ]
        return jsonify(
            topic=topic["topic"],
            chapter=topic["chapter"],
            papers=len({q["paper"] for q in questions}),
            totalPapers=len(analyzer.question_bank()["papers"]),
            questions=questions,
        )

    @app.post("/api/quiz")
    def quiz():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(message="Send a JSON body."), 400
        try:
            ids = _as_topic_ids(data.get("topicIds"), {t["id"] for t in analyzer.topics})
            count = _as_int(data.get("count", 5), "Question count", 1, 10)
        except ValueError as exc:
            return jsonify(message=str(exc)), 400
        if not ids or len(ids) > 8:
            return jsonify(message="Pick between 1 and 8 topics."), 400

        topics = [t for t in analyzer.topics if t["id"] in ids]
        past = _past_questions(ids, limit=8)
        past_out = [{"paper": q["paper"], "number": q["number"], "text": q["text"]} for q in past]

        if not analyzer.ai_enabled:
            return jsonify(
                mode="past",
                notice="AI quizzes need a GROQ_API_KEY. Here are past exam questions on these topics instead.",
                pastQuestions=past_out,
            )
        try:
            questions = generate_quiz(
                analyzer.client, config.GROQ_MODEL, topics, [q["text"] for q in past], count
            )
        except Exception as exc:  # network, rate limit, unusable reply
            log.warning("Quiz generation failed: %s", exc)
            return jsonify(
                mode="past",
                notice="Couldn't make an AI quiz just now. Here are past exam questions instead.",
                pastQuestions=past_out,
            )
        return jsonify(mode="ai", model=config.GROQ_MODEL, questions=questions, pastQuestions=past_out)

    return app


app = create_app()

if __name__ == "__main__":
    # Warm the cache in the background so the first request is fast.
    threading.Thread(target=app.config["analyzer"].analyze, daemon=True).start()
    log.info("Open http://127.0.0.1:%d in your browser", Config.PORT)
    app.run(host="127.0.0.1", port=Config.PORT, debug=Config.DEBUG)
