// Smart Study Planner frontend.
// The Flask backend serves this page, so API calls are same-origin. If the
// file is opened straight from disk, fall back to the default local server.
const API_BASE = location.protocol === 'file:' ? 'http://127.0.0.1:5000' : '';
const STORAGE_KEY = 'studyPlanner.v3';
const MAX_DAYS = 365;

const $ = (id) => document.getElementById(id);
const els = {
    form: $('planForm'),
    subject: $('subject'),
    examDate: $('examDate'),
    examDateHint: $('examDateHint'),
    hours: $('hoursPerDay'),
    score: $('targetScore'),
    ratingsBox: $('ratingsBox'),
    ratingsList: $('ratingsList'),
    ratingsCount: $('ratingsCount'),
    generateBtn: $('generateBtn'),
    resetBtn: $('resetBtn'),
    error: $('errorMessage'),
    serverStatus: $('serverStatus'),
    initial: $('initialMessage'),
    loading: $('loading'),
    output: $('output'),
    summary: $('summary'),
    analysisNote: $('analysisNote'),
    catchUpBanner: $('catchUpBanner'),
    catchUpText: $('catchUpText'),
    rescheduleBtn: $('rescheduleBtn'),
    progressBar: $('progressBar'),
    progressText: $('progressText'),
    priorityList: $('priorityList'),
    optionalBox: $('optionalBox'),
    optionalCount: $('optionalCount'),
    optionalList: $('optionalList'),
    scheduleList: $('scheduleList'),
    dayTemplate: $('dayTemplate'),
    ratingTemplate: $('ratingTemplate'),
    panel: $('panel'),
    panelTitle: $('panelTitle'),
    panelSubtitle: $('panelSubtitle'),
    panelBody: $('panelBody'),
};

// ---- Dates: plain local "YYYY-MM-DD" strings, never UTC ----

const pad = (n) => String(n).padStart(2, '0');
const toISO = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const fromISO = (s) => {
    const [y, m, d] = s.split('-').map(Number);
    return new Date(y, m - 1, d);
};
const todayISO = () => toISO(new Date());
const addDays = (iso, n) => {
    const d = fromISO(iso);
    d.setDate(d.getDate() + n);
    return toISO(d);
};
// Math.round absorbs the 23/25-hour days around daylight-saving changes.
const daysBetween = (a, b) => Math.round((fromISO(b) - fromISO(a)) / 86400000);
const formatDate = (iso, opts = { weekday: 'short', day: 'numeric', month: 'short' }) =>
    fromISO(iso).toLocaleDateString(undefined, opts);
const formatHours = (h) => `${Number.isInteger(h) ? h : h.toFixed(1)} h`;

// ---- Saved state, kept in localStorage ----
// { request: {subject, examDate, startDate, hoursPerDay, targetScore, chapterRatings},
//   plan, done: {key: true}, completedTopicIds: [ids finished in earlier plans] }

function loadState() {
    try {
        return JSON.parse(localStorage.getItem(STORAGE_KEY)) || null;
    } catch {
        return null;
    }
}

function saveState() {
    try {
        if (state) localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
        else localStorage.removeItem(STORAGE_KEY);
    } catch {
        /* storage full or disabled: the plan still works, just isn't saved */
    }
}

let state = loadState();
let chapters = []; // from /api/health

// Each piece of a topic has its own tick; other items are keyed by date.
const itemKey = (day, item, i) =>
    item.kind === 'topic'
        ? `topic:${item.topicId}:${item.part || 1}/${item.parts || 1}`
        : `${day.date}|${i}|${item.text}`;

// ---- UI helpers ----

function show(which) {
    for (const key of ['initial', 'loading', 'output']) {
        els[key].classList.toggle('hidden', key !== which);
    }
    els.loading.classList.toggle('flex', which === 'loading');
}

function setBusy(busy) {
    for (const el of els.form.querySelectorAll('input, select, button')) el.disabled = busy;
    els.rescheduleBtn.disabled = busy;
}

function showError(message, field) {
    els.error.textContent = message;
    els.error.classList.remove('hidden');
    for (const f of [els.examDate, els.hours, els.score]) f.removeAttribute('aria-invalid');
    if (field) {
        field.setAttribute('aria-invalid', 'true');
        field.focus();
    }
}

function hideError() {
    els.error.classList.add('hidden');
    els.error.textContent = '';
    for (const f of [els.examDate, els.hours, els.score]) f.removeAttribute('aria-invalid');
}

function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text; // textContent: never innerHTML for API data
    return node;
}

const BADGES = {
    study: ['Study', 'badge-study'],
    revision: ['Revision', 'badge-revision'],
    mock: ['Mock test', 'badge-mock'],
};

const SOURCE_TEXT = {
    ai: (a) => `Topic importance from AI analysis of ${a.papers} past papers (${a.model}) and how often each topic is asked.`,
    'ai-partial': (a) =>
        `AI analysed some papers (${a.model}); ${a.failedPapers.length} failed and used keyword counts. Generate again later to retry.`,
    keywords: (a) => `Topic importance from ${a.papers} past papers: how often each topic is asked, plus keyword counts in the papers and textbook.`,
};

// ---- Exam date field ----

function setDateLimits() {
    els.examDate.min = addDays(todayISO(), 1);
    els.examDate.max = addDays(todayISO(), MAX_DAYS);
}

function updateDateHint() {
    const value = els.examDate.value;
    if (!value) {
        els.examDateHint.textContent = 'Your plan runs from today until the day before the exam.';
        return;
    }
    const days = daysBetween(todayISO(), value);
    els.examDateHint.textContent =
        days < 1
            ? 'Pick a date after today.'
            : `${days} day${days === 1 ? '' : 's'} to prepare, ${formatDate(todayISO())} to ${formatDate(addDays(value, -1))}.`;
}

// ---- Chapter ratings ----

function renderRatings(saved = {}) {
    els.ratingsList.replaceChildren();
    chapters.forEach((chapter, n) => {
        const row = els.ratingTemplate.content.firstElementChild.cloneNode(true);
        row.querySelector('.rating-name').textContent = chapter;
        const group = row.querySelector('.rating-options');
        group.setAttribute('aria-label', chapter);
        for (const rating of ['weak', 'okay', 'strong']) {
            const id = `rate-${n}-${rating}`;
            const input = el('input');
            Object.assign(input, { type: 'radio', name: `rate-${n}`, id, value: rating });
            input.dataset.chapter = chapter;
            input.checked = (saved[chapter] || 'okay') === rating;
            const label = el('label', `r-${rating}`, rating[0].toUpperCase() + rating.slice(1));
            label.htmlFor = id;
            group.append(input, label);
        }
        els.ratingsList.append(row);
    });
    els.ratingsBox.classList.toggle('hidden', chapters.length === 0);
    updateRatingsCount();
}

function readRatings() {
    const ratings = {};
    for (const input of els.ratingsList.querySelectorAll('input:checked')) {
        if (input.value !== 'okay') ratings[input.dataset.chapter] = input.value;
    }
    return ratings;
}

function updateRatingsCount() {
    const n = Object.keys(readRatings()).length;
    els.ratingsCount.textContent = n ? `· ${n} rated` : '';
}

// ---- Rendering the plan ----

function dayDate(day) {
    return addDays(state.request.startDate, day.day - 1);
}

function renderPlan({ scrollToToday = false } = {}) {
    const { plan, request } = state;
    const today = todayISO();
    els.scheduleList.replaceChildren();

    plan.schedule.forEach((day) => {
        day.date = dayDate(day);
        const card = els.dayTemplate.content.firstElementChild.cloneNode(true);
        const title = card.querySelector('.day-title');
        title.textContent = `Day ${day.day}`;
        if (day.date === today) {
            card.classList.add('today');
            title.append(el('span', 'today-chip', 'Today'));
        } else if (day.date < today) {
            card.classList.add('past');
        }
        card.querySelector('.day-date').textContent = formatDate(day.date);
        card.querySelector('.day-hours').textContent = day.hours ? `≈ ${formatHours(day.hours)}` : '';
        const [label, cls] = BADGES[day.type] || BADGES.study;
        const badge = card.querySelector('.day-badge');
        badge.textContent = label;
        badge.classList.add(cls);

        const list = card.querySelector('.day-items');
        day.items.forEach((item, i) => {
            const li = el('li');
            const labelEl = el('label', 'task');
            const box = el('input');
            box.type = 'checkbox';
            box.dataset.key = itemKey(day, item, i);
            box.checked = Boolean(state.done[box.dataset.key]);
            const text = el('span');
            if (item.priority) {
                const dot = el('span', `dot dot-${item.priority}`);
                dot.title = `${item.priority} priority`;
                text.append(dot);
            }
            text.append(item.text);
            if (item.chapter && day.type === 'study') text.append(el('span', 'chapter', item.chapter));
            labelEl.append(box, text);
            if (item.hours && day.type === 'study') labelEl.append(el('span', 'hours', formatHours(item.hours)));
            li.append(labelEl);
            if (item.kind === 'topic' && (item.part || 1) === 1 && item.asked) {
                li.append(askedChip(item.topicId, item.asked, plan.analysis?.papers));
            }
            list.append(li);
        });

        const topicIds = [...new Set(day.items.filter((i) => i.kind === 'topic').map((i) => i.topicId))];
        if (day.type === 'study' && topicIds.length) {
            const quizBtn = card.querySelector('.quiz-btn');
            quizBtn.classList.remove('hidden');
            quizBtn.addEventListener('click', () => openQuiz(topicIds, day));
        }
        els.scheduleList.append(card);
    });

    els.priorityList.replaceChildren(
        ...plan.priorities.map((p, n) => {
            const li = el('li');
            const link = el('button', 'priority-link', `${n + 1}. ${p.topic}`);
            link.type = 'button';
            if (p.id) link.addEventListener('click', () => openTopicQuestions(p.id));
            else link.disabled = true; // plan saved before past questions existed
            const meta = p.asked ? `${p.chapter} · ${askedText(p.asked, plan.analysis?.papers)}` : p.chapter;
            li.append(link, el('span', 'priority-meta', meta));
            return li;
        })
    );
    const optional = plan.optional || [];
    els.optionalBox.classList.toggle('hidden', optional.length === 0);
    els.optionalCount.textContent = optional.length;
    els.optionalList.replaceChildren(...optional.map((t) => el('li', '', `${t.topic} (${t.chapter})`)));

    const doneBefore = state.completedTopicIds.length;
    els.summary.textContent = [
        `Exam ${formatDate(request.examDate, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })}`,
        `${plan.schedule.length} days`,
        `${formatHours(plan.hoursPerDay ?? request.hoursPerDay)} a day`,
        `target ${request.targetScore}%`,
        doneBefore ? `${doneBefore} topics already done` : null,
    ]
        .filter(Boolean)
        .join(' · ');
    const describe = SOURCE_TEXT[plan.analysis?.source];
    els.analysisNote.textContent = describe ? describe(plan.analysis) : '';

    updateProgress();
    show('output');
    if (scrollToToday) {
        const todayCard = els.scheduleList.querySelector('.day-card.today');
        if (todayCard && todayCard !== els.scheduleList.firstElementChild) {
            todayCard.scrollIntoView({ block: 'center' });
        }
    }
}

function unfinishedPastItems() {
    const today = todayISO();
    let count = 0;
    for (const card of els.scheduleList.querySelectorAll('.day-card.past')) {
        count += card.querySelectorAll('input[type="checkbox"]:not(:checked)').length;
    }
    return { count, startedBeforeToday: state.request.startDate < today };
}

function updateCatchUp() {
    const today = todayISO();
    const examPassed = state.request.examDate <= today;
    const { count, startedBeforeToday } = unfinishedPastItems();
    let message = '';
    if (examPassed) {
        message = 'Your exam date has passed. Pick a new date to make a new plan.';
    } else if (count > 0) {
        message = `You have ${count} unfinished item${count === 1 ? '' : 's'} from earlier days. Reschedule to fit what's left into the days before your exam.`;
    } else if (startedBeforeToday) {
        message = 'All caught up. You can re-plan from today if your hours or chapter ratings have changed.';
    }
    els.catchUpText.textContent = message;
    els.catchUpBanner.classList.toggle('hidden', !message);
    els.rescheduleBtn.classList.toggle('hidden', examPassed);
    els.rescheduleBtn.textContent = count > 0 ? 'Reschedule from today' : 'Re-plan from today';
}

function updateProgress() {
    const boxes = [...els.scheduleList.querySelectorAll('input[type="checkbox"]')];
    const done = boxes.filter((b) => b.checked).length;
    const pct = boxes.length ? Math.round((done / boxes.length) * 100) : 0;
    els.progressBar.style.width = `${pct}%`;
    els.progressText.textContent = `${done}/${boxes.length} · ${pct}%`;
    els.scheduleList.querySelectorAll('.day-card').forEach((card) => {
        const cardBoxes = [...card.querySelectorAll('input')];
        card.classList.toggle('done', cardBoxes.length > 0 && cardBoxes.every((b) => b.checked));
    });
    updateCatchUp();
}

// ---- Past questions and quizzes ----

function askedText(asked, totalPapers) {
    if (!asked || !asked.questions) return 'not asked in these past papers';
    const of = totalPapers ? ` of ${totalPapers}` : '';
    return `asked in ${asked.papers}${of} paper${asked.papers === 1 ? '' : 's'} · ${asked.questions} question${asked.questions === 1 ? '' : 's'}`;
}

function askedChip(topicId, asked, totalPapers) {
    if (!asked.questions) return el('p', 'asked-none', 'Not in these past papers');
    const papers = totalPapers ? `${asked.papers}/${totalPapers}` : asked.papers;
    const chip = el('button', 'asked-chip', `📄 ${papers} papers · ${asked.questions} Q${asked.questions === 1 ? '' : 's'}`);
    chip.setAttribute('aria-label', `Past questions: ${askedText(asked, totalPapers)}`);
    chip.type = 'button';
    chip.title = 'Show the past exam questions on this topic';
    chip.addEventListener('click', () => openTopicQuestions(topicId));
    return chip;
}

let panelToken = 0; // ignore replies to a panel the user has since replaced

function openPanel(title, subtitle) {
    panelToken += 1;
    els.panelTitle.textContent = title;
    els.panelSubtitle.textContent = subtitle;
    els.panelBody.replaceChildren(el('p', 'text-gray-400', 'Loading…'));
    if (!els.panel.open) els.panel.showModal();
    els.panelBody.scrollTop = 0;
    return panelToken;
}

async function getJson(url, options) {
    const res = await fetch(`${API_BASE}${url}`, options);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || `Server error (${res.status}).`);
    return data;
}

function pyqCard(q, extra) {
    const card = el('article', 'pyq');
    card.append(el('p', 'pyq-meta', `${q.paper} · Question ${q.number}`), el('p', 'pyq-text', q.text));
    if (extra) card.append(el('p', 'pyq-also', extra));
    return card;
}

async function openTopicQuestions(topicId) {
    const token = openPanel('Past exam questions', '');
    try {
        const data = await getJson(`/api/topics/${topicId}/questions`);
        if (token !== panelToken) return;
        els.panelTitle.textContent = data.topic;
        els.panelSubtitle.textContent =
            `${data.chapter} · asked in ${data.papers} of ${data.totalPapers} papers, ` +
            `${data.questions.length} question${data.questions.length === 1 ? '' : 's'}`;
        els.panelBody.replaceChildren(
            ...(data.questions.length
                ? data.questions.map((q) =>
                      pyqCard(q, q.alsoAbout.length ? `Also about: ${q.alsoAbout.join(', ')}` : '')
                  )
                : [el('p', 'text-gray-400', 'No questions on this topic in the past papers loaded.')])
        );
    } catch (err) {
        if (token === panelToken) els.panelBody.replaceChildren(el('p', 'notice', err.message));
    }
}

async function openQuiz(topicIds, day) {
    const token = openPanel(`Day ${day.day} quiz`, 'Writing questions on today\'s topics…');
    try {
        const data = await getJson('/api/quiz', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ topicIds, count: 5 }),
        });
        if (token !== panelToken) return;
        if (data.mode === 'ai') {
            els.panelSubtitle.textContent = `${data.questions.length} questions written by AI (${data.model}). Check anything surprising against your textbook.`;
            renderQuiz(data.questions);
        } else {
            els.panelSubtitle.textContent = 'Past exam questions on today\'s topics';
            const body = [el('p', 'notice', data.notice)];
            body.push(
                ...(data.pastQuestions.length
                    ? data.pastQuestions.map((q) => pyqCard(q))
                    : [el('p', 'text-gray-400', 'No past questions on these topics.')])
            );
            els.panelBody.replaceChildren(...body);
        }
    } catch (err) {
        if (token === panelToken) els.panelBody.replaceChildren(el('p', 'notice', err.message));
    }
}

function renderQuiz(questions) {
    let answered = 0;
    let correct = 0;
    const score = el('p', 'quiz-score mb-4', `0 / ${questions.length} answered`);
    const updateScore = () => {
        score.textContent =
            answered === questions.length
                ? `Done: ${correct} / ${questions.length} correct`
                : `${correct} correct · ${answered} / ${questions.length} answered`;
    };

    const cards = questions.map((q, n) => {
        const card = el('section', 'quiz-q');
        card.append(el('h3', '', `${n + 1}. ${q.question}`));
        const buttons = q.options.map((option, i) => {
            const b = el('button', 'quiz-option', `${'ABCD'[i]}. ${option}`);
            b.type = 'button';
            b.addEventListener('click', () => {
                buttons.forEach((x) => (x.disabled = true));
                buttons[q.answer].classList.add('correct');
                if (i !== q.answer) b.classList.add('wrong');
                else correct += 1;
                answered += 1;
                updateScore();
                if (q.explanation) card.append(el('p', 'quiz-explain', q.explanation));
            });
            return b;
        });
        card.append(...buttons);
        return card;
    });
    els.panelBody.replaceChildren(score, ...cards);
}

// ---- Talking to the backend ----

async function requestPlan(request, completedTopicIds) {
    show('loading');
    setBusy(true);
    try {
        const response = await fetch(`${API_BASE}/api/generate-schedule`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ...request, completedTopicIds }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.message || `Server error (${response.status}).`);

        state = { request, plan: data, done: {}, completedTopicIds };
        saveState();
        renderPlan();
        els.output.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (err) {
        console.error(err);
        if (state) renderPlan();
        else show('initial');
        const offline = err instanceof TypeError; // fetch() network failure
        showError(
            offline
                ? 'Cannot reach the backend. Start it with "python app.py" in the backend folder.'
                : err.message
        );
    } finally {
        setBusy(false);
    }
}

/**
 * Topic ids finished so far: earlier plans, plus topics in this plan with
 * every part ticked. A half-done topic is planned again in full.
 */
function finishedTopicIds() {
    const ids = new Set(state?.completedTopicIds || []);
    const tally = {}; // topicId -> [parts, ticked]
    for (const day of state?.plan?.schedule || []) {
        day.items.forEach((item, i) => {
            if (item.kind !== 'topic') return;
            const t = (tally[item.topicId] ||= [0, 0]);
            t[0] += 1;
            if (state.done[itemKey(day, item, i)]) t[1] += 1;
        });
    }
    for (const [id, [parts, ticked]] of Object.entries(tally)) {
        if (parts === ticked) ids.add(Number(id));
    }
    return [...ids].sort((a, b) => a - b);
}

function readForm() {
    const examDate = els.examDate.value;
    const days = examDate ? daysBetween(todayISO(), examDate) : NaN;
    if (!examDate || !(days >= 1)) return { error: 'Pick an exam date after today.', field: els.examDate };
    if (days > MAX_DAYS) return { error: `Pick an exam date within ${MAX_DAYS} days.`, field: els.examDate };

    const hoursPerDay = Number(els.hours.value);
    if (!els.hours.value || !(hoursPerDay >= 0.5 && hoursPerDay <= 16)) {
        return { error: 'Hours a day must be between 0.5 and 16.', field: els.hours };
    }
    const targetScore = Number(els.score.value);
    if (!els.score.value || !Number.isInteger(targetScore) || targetScore < 1 || targetScore > 100) {
        return { error: 'Target score must be a whole number from 1 to 100.', field: els.score };
    }
    return {
        request: {
            subject: els.subject.value,
            examDate,
            startDate: todayISO(),
            preparationDays: days,
            hoursPerDay,
            targetScore,
            chapterRatings: readRatings(),
        },
    };
}

async function generate(event) {
    event.preventDefault();
    hideError();
    const { request, error, field } = readForm();
    if (error) return showError(error, field);

    let completed = [];
    const finished = finishedTopicIds();
    if (finished.length) {
        completed = confirm(
            `Keep the ${finished.length} topic${finished.length === 1 ? '' : 's'} you've finished out of the new plan?\n\nOK = keep them as done. Cancel = start from scratch.`
        )
            ? finished
            : [];
    }
    await requestPlan(request, completed);
}

async function reschedule() {
    if (!state) return;
    hideError();
    const today = todayISO();
    const days = daysBetween(today, state.request.examDate);
    if (days < 1) return showError('Your exam date has passed. Pick a new date.', els.examDate);
    const request = {
        ...state.request,
        startDate: today,
        preparationDays: days,
        hoursPerDay: Number(els.hours.value) || state.request.hoursPerDay,
        chapterRatings: readRatings(),
    };
    await requestPlan(request, finishedTopicIds());
}

// ---- Calendar export (.ics) ----

function icsEscape(text) {
    return String(text).replace(/\\/g, '\\\\').replace(/;/g, '\\;').replace(/,/g, '\\,').replace(/\r?\n/g, '\\n');
}

/** Fold lines to 75 bytes, as the iCalendar format (RFC 5545) requires. */
function icsFold(line) {
    const enc = new TextEncoder();
    const parts = [];
    let current = '';
    let bytes = 0;
    for (const ch of line) {
        const size = enc.encode(ch).length;
        if (bytes + size > (parts.length ? 74 : 75)) {
            parts.push(current);
            current = '';
            bytes = 0;
        }
        current += ch;
        bytes += size;
    }
    parts.push(current);
    return parts.join('\r\n ');
}

function buildIcs() {
    const stamp = new Date().toISOString().replace(/[-:]/g, '').replace(/\.\d+Z$/, 'Z');
    const lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//Session Planner//Study Schedule//EN',
        'CALSCALE:GREGORIAN',
        'METHOD:PUBLISH',
        'X-WR-CALNAME:Study plan',
    ];
    for (const day of state.plan.schedule) {
        const date = dayDate(day);
        const [label] = BADGES[day.type] || BADGES.study;
        const hours = day.hours ? ` (${formatHours(day.hours)})` : '';
        const description = day.items
            .map((i) => `- ${i.text}${i.chapter && day.type === 'study' ? ` [${i.chapter}]` : ''}`)
            .join('\n');
        lines.push(
            'BEGIN:VEVENT',
            `UID:${state.request.startDate}-day${day.day}@session-planner`,
            `DTSTAMP:${stamp}`,
            `DTSTART;VALUE=DATE:${date.replace(/-/g, '')}`,
            `DTEND;VALUE=DATE:${addDays(date, 1).replace(/-/g, '')}`,
            `SUMMARY:${icsEscape(`Day ${day.day}: ${label}${hours}`)}`,
            `DESCRIPTION:${icsEscape(description)}`,
            'TRANSP:TRANSPARENT',
            'END:VEVENT'
        );
    }
    lines.push('END:VCALENDAR');
    return lines.map(icsFold).join('\r\n') + '\r\n';
}

function downloadIcs() {
    if (!state) return;
    const blob = new Blob([buildIcs()], { type: 'text/calendar;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = el('a');
    link.href = url;
    link.download = `study-plan-${state.request.examDate}.ics`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ---- Other actions ----

function reset() {
    if (state && Object.keys(state.done).length && !confirm('Clear this schedule and your progress?')) return;
    els.form.reset();
    renderRatings();
    hideError();
    updateDateHint();
    state = null;
    saveState();
    show('initial');
}

async function checkServer() {
    try {
        const info = await (await fetch(`${API_BASE}/api/health`)).json();
        chapters = info.chapters || [];
        renderRatings(state?.request?.chapterRatings);
        els.serverStatus.textContent = info.aiEnabled
            ? `Backend connected · AI analysis on (${info.model})`
            : 'Backend connected · AI off (no GROQ_API_KEY), using keyword analysis';
    } catch {
        els.serverStatus.textContent = 'Backend not reachable. Start it with "python app.py".';
    }
}

// ---- Wire up ----

els.form.addEventListener('submit', generate);
els.resetBtn.addEventListener('click', reset);
els.examDate.addEventListener('input', updateDateHint);
els.ratingsList.addEventListener('change', updateRatingsCount);
els.rescheduleBtn.addEventListener('click', reschedule);
$('icsBtn').addEventListener('click', downloadIcs);
$('panelClose').addEventListener('click', () => els.panel.close());
els.panel.addEventListener('click', (e) => {
    if (e.target === els.panel) els.panel.close(); // click on the backdrop
});
$('printBtn').addEventListener('click', () => window.print());
$('clearProgressBtn').addEventListener('click', () => {
    if (!state) return;
    state.done = {};
    saveState();
    renderPlan();
});
els.scheduleList.addEventListener('change', (e) => {
    const key = e.target.dataset?.key;
    if (!key || !state) return;
    if (e.target.checked) state.done[key] = true;
    else delete state.done[key];
    saveState();
    updateProgress();
});

$('currentYear').textContent = new Date().getFullYear();
setDateLimits();
if (state?.plan?.schedule) {
    els.examDate.value = state.request.examDate;
    els.hours.value = state.request.hoursPerDay;
    els.score.value = state.request.targetScore;
    renderPlan({ scrollToToday: true });
}
updateDateHint();
checkServer();
