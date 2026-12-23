"""Configuration for the Session Planner backend.

Every setting can be overridden with an environment variable (or a line in
backend/.env, which is git-ignored). Secrets have no defaults on purpose.
"""

import os

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


class Config:
    DATA_DIR = os.path.join(BASE_DIR, "data")
    CURRICULUM_FILE_PATH = os.path.join(DATA_DIR, "biology_curriculum.json")
    PYQS_DIR = os.path.join(DATA_DIR, "pyqs")
    TEXTBOOKS_DIR = os.path.join(DATA_DIR, "textbooks")
    CACHE_DIR = os.path.join(BASE_DIR, "cache")
    FRONTEND_DIR = os.path.join(os.path.dirname(BASE_DIR), "frontend")

    # Groq. Leave GROQ_API_KEY unset to run with keyword analysis only.
    GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
    # llama3-8b-8192 (the old default) was shut down by Groq on 2025-08-30.
    # Check https://console.groq.com/docs/deprecations when changing this.
    GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b").strip()
    # How much of each PYQ paper is sent to the model, in characters.
    # Kept modest so free-tier token-per-minute limits are not hit.
    AI_MAX_CHARS_PER_DOC = int(os.getenv("AI_MAX_CHARS_PER_DOC", "12000"))

    PORT = int(os.getenv("PORT", os.getenv("FLASK_RUN_PORT", "5000")))
    DEBUG = os.getenv("FLASK_DEBUG", "").lower() in ("1", "true", "yes")

    MAX_DAYS = 365
