"""Short multiple-choice quizzes on a day's topics, written by a Groq model."""

import json
import re

MAX_EXAMPLE_CHARS = 2500
_LETTERS = "ABCD"


def build_quiz_prompt(topics, examples, count):
    names = "\n".join(f"- {t['topic']} ({t['chapter']})" for t in topics)
    sample = "\n\n".join(examples)[:MAX_EXAMPLE_CHARS]
    return (
        f"Write {count} multiple-choice questions for a Class 12 CBSE Biology student "
        "revising these NCERT topics:\n"
        f"{names}\n\n"
        "Rules:\n"
        "- Spread the questions across the topics.\n"
        "- Each question has exactly 4 options and exactly one correct answer.\n"
        "- Stick to facts in the NCERT Class 12 Biology textbook.\n"
        "- Mix recall with understanding, like real board exam questions.\n"
        "- Give a one or two sentence explanation of the correct answer.\n\n"
        + (f"Past board exam questions on these topics, for style:\n---\n{sample}\n---\n\n" if sample else "")
        + 'Reply with JSON only, in this shape: {"questions": [{"question": "...", '
        '"options": ["...", "...", "...", "..."], "answer": 0, "explanation": "..."}]} '
        "where answer is the index (0-3) of the correct option."
    )


def _answer_index(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= 3 else None
    if isinstance(value, str):
        v = value.strip().upper().strip("().")
        if len(v) == 1 and v in _LETTERS:
            return _LETTERS.index(v)
        if v.isdigit() and 0 <= int(v) <= 3:
            return int(v)
    return None


def _clean_option(text):
    # Models sometimes prefix options with "A) " or "(B) ".
    return re.sub(r"^\(?[A-Da-d][).:]\s+", "", str(text).strip())


def parse_quiz(content, limit):
    """Validated questions from the model's JSON reply; drops anything malformed."""
    data = json.loads(content)
    items = data.get("questions", []) if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    quiz = []
    for item in items:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question", "")).strip()
        options = item.get("options")
        answer = _answer_index(item.get("answer"))
        if not question or not isinstance(options, list) or len(options) != 4 or answer is None:
            continue
        options = [_clean_option(o) for o in options]
        if any(not o for o in options) or len({o.lower() for o in options}) != 4:
            continue
        quiz.append(
            {
                "question": question,
                "options": options,
                "answer": answer,
                "explanation": str(item.get("explanation", "")).strip(),
            }
        )
        if len(quiz) == limit:
            break
    return quiz


def generate_quiz(client, model, topics, examples, count=5):
    kwargs = {}
    if model.startswith("openai/gpt-oss"):
        kwargs["reasoning_effort"] = "low"
    completion = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": "You write accurate biology exam questions. You reply with JSON only."},
            {"role": "user", "content": build_quiz_prompt(topics, examples, count)},
        ],
        response_format={"type": "json_object"},
        temperature=0.7,  # some variety between attempts
        **kwargs,
    )
    quiz = parse_quiz(completion.choices[0].message.content, count)
    if not quiz:
        raise ValueError("The model's reply had no usable questions.")
    return quiz
