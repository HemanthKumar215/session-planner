# 📚 Session Planner

A personalised study schedule generator for Class 12 Biology. It works out which
topics matter most from past year question papers (PYQs) and the NCERT textbook,
then builds a day-by-day plan for the number of days you have left and the score
you are aiming for.

## Features

- **Topic importance from past papers.** Every syllabus topic is scored by how often
  it shows up in the PYQs (weighted most) and the textbook. With a
  [Groq](https://console.groq.com) API key, an AI model also reads each paper and
  rates how heavily each topic is examined.
- **Built around your exam date.** Pick the date and every day of the plan gets a real
  date, with today highlighted.
- **Fits your hours.** Each day is filled with about the number of hours you can study.
  A topic takes 1–2 hours depending on how important it is. Long topics carry over to the
  next day ("part 1 of 2").
- **Rate your chapters.** Mark chapters as weak or strong. Weak chapters move up and get
  more time, and strong ones get less.
- **Catch up after missed days.** If you fall behind, *Reschedule from today* fits
  everything you haven't ticked into the days left, and skips the topics you've finished.
- **A complete plan every time.** Exactly one entry per day, topics in syllabus order,
  revision days near the end and a full mock test on the last day.
- **Goal-aware coverage.** A 90%+ target covers the whole syllabus when there is time.
  Lower targets focus on the highest-weight topics and list what was left out.
- **Progress tracking.** Tick topics off as you go. Your plan and progress are saved
  in the browser.
- **Export.** *Add to calendar* downloads an `.ics` file for Google Calendar, Apple
  Calendar or Outlook. You can also print the plan or save it as a PDF.
- **Works without an API key.** It falls back to keyword analysis.
- **Fast after the first run.** Analysis results are cached in `backend/cache/`.

## Project structure

```
session-planner/
├── backend/
│   ├── app.py              # Flask API + serves the frontend
│   ├── planner.py          # topic analysis (keywords + Groq) and schedule builder
│   ├── utils.py            # PDF/text reading helpers
│   ├── config.py           # settings, read from environment / .env
│   ├── .env.example        # copy to .env and add your key
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   ├── tests/              # pytest suite
│   └── data/
│       ├── biology_curriculum.json
│       ├── pyqs/           # past papers (.pdf or .txt)
│       └── textbooks/      # textbook (.pdf or .txt)
└── frontend/
    ├── index.html
    ├── script.js
    └── style.css
```

## Setup

You need Python 3.9 or newer.

```bash
git clone https://github.com/HemanthKumar215/session-planner.git
cd session-planner/backend
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### Optional: enable AI analysis

1. Create a key at <https://console.groq.com/keys>.
2. Copy `backend/.env.example` to `backend/.env` and set `GROQ_API_KEY=` to your key.

`backend/.env` is git-ignored. **Never commit a real key.** If one is ever pushed,
revoke it in the Groq console straight away, because deleting it in a later commit does
not remove it from the git history.

The default model is `openai/gpt-oss-20b`. Groq retires models regularly, so if requests
start failing, check <https://console.groq.com/docs/deprecations> and set `GROQ_MODEL`
in `.env`.

## Run

```bash
cd backend
python app.py
```

Then open <http://127.0.0.1:5000>. The first run reads every PDF, which takes about a
minute for the textbook. The results are cached, so later runs start instantly.
The cache refreshes by itself when you add, change or remove files in `data/`.

## Tests

```bash
cd backend
pip install -r requirements-dev.txt
pytest
```

## Adding material

Drop more past papers into `backend/data/pyqs/` (PDF or TXT) and restart. Scanned PDFs
(images with no text layer) need OCR first. The app logs a warning for any file
it cannot read.

## Tech

Flask, pypdf, Groq API, plain HTML/JS with Tailwind (CDN).
