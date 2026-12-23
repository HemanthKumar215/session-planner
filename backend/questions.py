"""Past-question bank: split PYQ papers into questions and match them to topics."""

import os
import re

QUESTIONS_VERSION = "5"  # bump when extraction or matching changes

_GARBLED = re.compile(r"[$\{\}>\ufffd]")
_HAS_WORD = re.compile(r"[A-Za-z]{3,}")
_QUESTION_START = re.compile(r"^(\d{1,2})\.(?:\s+(.*))?$")
_NUMBER_ONLY = re.compile(r"^\d{1,2}\.$")
# Hindi text that came out as short mixed-case junk, e.g. "AWdm", "XmX"
_REAL_MIXED_CASE = {
    "mRNA", "tRNA", "rRNA", "hnRNA", "snRNA", "dsRNA", "cDNA", "rDNA", "hCG", "hPL",
    "IgA", "IgG", "IgM", "IgE", "IgD", "EcoRI", "BamHI", "HindII", "HindIII", "pH",
    "ZnS", "NaCl", "CaCl", "SalI", "PstI", "ClaI", "PvuI", "PvuII", "pUC",
}
_JUNK_WORD = re.compile(r"^[A-Za-z]*(?:[a-z][A-Z]|[A-Z]{2,}[a-z])[A-Za-z]*$")
_INSTRUCTION = re.compile(
    r"^(for questions?|questions? (no|number)|section\s+[a-e]\b|general instructions|"
    r"\d+ sub-questions|each question has|"
    r"note\s*:|candidates must|please check|\(?[ivx]+\)\s*please|q\.p\. code)",
    re.IGNORECASE,
)
# Marks printed at the end of a line: "... and why ? 1 2 1" or "...    3"
_TRAILING_MARKS_AFTER_PUNCT = re.compile(r"([?.:)])\s+[\d\s+=]+$")
_TRAILING_MARKS_SPACED = re.compile(r"\s{2,}[\d\s+=]+$")
_PAPER_CODE = re.compile(r"\b(\d{2}/\d{1,2}/\d{1,2})(?:-\d+)?\b")

MAX_QUESTION_CHARS = 900


def readable_lines(text):
    """English lines of a bilingual paper, with marks stripped from line ends.

    Looser than planner.english_lines: here the text is shown to students,
    so options, table rows and short sub-parts are kept.
    """
    out = []
    for raw in text.splitlines():
        if _GARBLED.search(raw):
            continue
        raw = _TRAILING_MARKS_SPACED.sub("", raw.rstrip())  # needs the original spacing
        line = _TRAILING_MARKS_AFTER_PUNCT.sub(r"\1", " ".join(raw.split()))
        # garbled Hindi often ends in "&" (how the danda comes out)
        if _mostly_junk(line) or (line.endswith("&") and len(line.split()) <= 4):
            continue
        # a bare "20." is kept: the question text may be on the next line
        if _HAS_WORD.search(line) or _NUMBER_ONLY.match(line):
            out.append(line)
    return out


def _mostly_junk(line):
    """True if at least half the words look like garbled Hindi.

    One-letter tokens such as option labels "(C)" do not count either way.
    """
    junk = real = 0
    for token in line.split():
        w = token.strip(".,:;()?!'\"")
        if len(w) <= 1 or not re.search(r"[A-Za-z]", w):
            continue
        if re.search(r"[`^~|\\]", w) or (
            w.isalpha() and _JUNK_WORD.match(w) and w not in _REAL_MIXED_CASE
        ):
            junk += 1
        else:
            real += 1
    return junk > 0 and junk >= real


def split_questions(text):
    """Split paper text into [{number, text}] using sequential numbering.

    Only "N." where N is the next expected number starts a question, so
    figures like "8.1 per cent" or list items do not split a question.
    """
    questions = []
    current = None
    expected = 1
    for line in readable_lines(text):
        m = _QUESTION_START.match(line)
        # accept the next number, or the one after if a question went missing
        skipped_ok = m and int(m.group(1)) == expected + 1 and _HAS_WORD.search(m.group(2) or "")
        if m and (int(m.group(1)) == expected or skipped_ok):
            number = int(m.group(1))
            current = {"number": number, "lines": [m.group(2) or ""]}
            questions.append(current)
            expected = number + 1
            continue
        if current is None or _INSTRUCTION.match(line):
            continue
        current["lines"].append(line)

    result = []
    for q in questions:
        body = "\n".join(q["lines"]).strip()
        if len(body) > MAX_QUESTION_CHARS:
            body = body[:MAX_QUESTION_CHARS].rsplit(" ", 1)[0] + " …"
        if _HAS_WORD.search(body):
            result.append({"number": q["number"], "text": body})
    return result


def paper_label(text, path):
    """A readable name: the CBSE paper code if found, else the file name."""
    m = _PAPER_CODE.search(text[:400])
    if m:
        return f"Paper {m.group(1)}"
    return os.path.splitext(os.path.basename(path))[0]


def _term_weight(term):
    # Multi-word phrases are more specific than single words, and so are
    # identifiers like "EcoRI" or "pBR322" (capitals or digits after the start).
    weight = 1 + 0.5 * (len(term.split()) - 1)
    if re.search(r"[A-Z0-9]", term[1:]) and not term.isupper():
        weight += 0.5
    return weight


class TopicMatcher:
    """Find which topics a piece of text is about, from topic search terms."""

    def __init__(self, topics, terms_for):
        self.patterns = []  # (topic_id, compiled regex, weight)
        for t in topics:
            for term in terms_for(t):
                norm = _normalize(term)
                if not norm:
                    continue
                if norm.isupper():
                    rx = re.compile(r"\b" + re.escape(norm) + r"s?\b")
                else:
                    rx = re.compile(r"\b" + re.escape(norm.lower()) + r"s?\b", re.IGNORECASE)
                self.patterns.append((t["id"], rx, _term_weight(norm)))

    def scores(self, text):
        norm = _normalize(text)
        found = {}
        for tid, rx, weight in self.patterns:
            if rx.search(norm):
                found[tid] = found.get(tid, 0) + weight
        return found

    def match(self, text, max_topics=2, ratio=0.6):
        """Best topic ids for the text, best first; [] if nothing matches."""
        found = self.scores(text)
        if not found:
            return []
        ranked = sorted(found.items(), key=lambda kv: (-kv[1], kv[0]))
        best = ranked[0][1]
        return [tid for tid, s in ranked[:max_topics] if s >= best * ratio]


def _normalize(text):
    return re.sub(r"[\s\-\u2010-\u2014]+", " ", text.replace("\u2019", "'")).strip()


def build_question_bank(docs, topics, terms_for):
    """docs: {path: text}. Returns {papers: [...], questions: [...]}."""
    matcher = TopicMatcher(topics, terms_for)
    papers, questions = [], []
    for path in sorted(docs):
        text = docs[path]
        label = paper_label(text, path)
        papers.append({"file": os.path.basename(path), "label": label})
        for q in split_questions(text):
            questions.append(
                {
                    "paper": label,
                    "number": q["number"],
                    "text": q["text"],
                    "topics": matcher.match(q["text"]),
                }
            )
    return {"papers": papers, "questions": questions}


def topic_stats(bank):
    """{topic_id: {"questions": n, "papers": m}} from a question bank."""
    stats = {}
    for q in bank["questions"]:
        for tid in q["topics"]:
            s = stats.setdefault(tid, {"questions": 0, "papers": set()})
            s["questions"] += 1
            s["papers"].add(q["paper"])
    return {tid: {"questions": s["questions"], "papers": len(s["papers"])} for tid, s in stats.items()}
