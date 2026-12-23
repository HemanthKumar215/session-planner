// Smart Study Planner frontend.
// The Flask backend serves this page, so API calls are same-origin. If the
// file is opened straight from disk, fall back to the default local server.
const API_BASE = location.protocol === 'file:' ? 'http://127.0.0.1:5000' : '';
const STORAGE_KEY = 'studyPlanner.v2';

const $ = (id) => document.getElementById(id);
const els = {
    form: $('planForm'),
    subject: $('subject'),
    days: $('preparationDays'),
    score: $('targetScore'),
    generateBtn: $('generateBtn'),
    resetBtn: $('resetBtn'),
    error: $('errorMessage'),
    serverStatus: $('serverStatus'),
    initial: $('initialMessage'),
    loading: $('loading'),
    output: $('output'),
    summary: $('summary'),
    progressBar: $('progressBar'),
    progressText: $('progressText'),
    priorityList: $('priorityList'),
    optionalBox: $('optionalBox'),
    optionalCount: $('optionalCount'),
    optionalList: $('optionalList'),
    scheduleList: $('scheduleList'),
    dayTemplate: $('dayTemplate'),
};

// ---- Saved state: last plan plus ticked items, kept in localStorage ----

function loadState() {
    try {
        return JSON.parse(localStorage.getItem(STORAGE_KEY)) || null;
    } catch {
        return null;
    }
}

function saveState(state) {
    try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch {
        /* storage full or disabled: the plan still works, just isn't saved */
    }
}

let state = loadState(); // { request, plan, done: { "day:index": true } }

// ---- UI helpers ----

function show(which) {
    for (const key of ['initial', 'loading', 'output']) {
        els[key].classList.toggle('hidden', key !== which);
        if (key === 'loading') els.loading.classList.toggle('flex', which === 'loading');
    }
}

function setBusy(busy) {
    for (const el of [els.subject, els.days, els.score, els.generateBtn, els.resetBtn]) {
        el.disabled = busy;
    }
}

function showError(message, field) {
    els.error.textContent = message;
    els.error.classList.remove('hidden');
    for (const f of [els.days, els.score]) f.removeAttribute('aria-invalid');
    if (field) {
        field.setAttribute('aria-invalid', 'true');
        field.focus();
    }
}

function hideError() {
    els.error.classList.add('hidden');
    els.error.textContent = '';
    for (const f of [els.days, els.score]) f.removeAttribute('aria-invalid');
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
    ai: (a) => `Topic importance from AI analysis of ${a.papers} past papers (${a.model}).`,
    'ai-partial': (a) =>
        `AI analysed some papers (${a.model}); ${a.failedPapers.length} failed and used keyword counts. Generate again later to retry.`,
    keywords: (a) => `Topic importance from keyword counts in ${a.papers} past papers and the textbook.`,
};

// ---- Rendering ----

function renderPlan() {
    const { plan, request } = state;
    els.scheduleList.replaceChildren();

    plan.schedule.forEach((day) => {
        const card = els.dayTemplate.content.firstElementChild.cloneNode(true);
        card.querySelector('.day-title').textContent = `Day ${day.day}`;
        const [label, cls] = BADGES[day.type] || BADGES.study;
        const badge = card.querySelector('.day-badge');
        badge.textContent = label;
        badge.classList.add(cls);

        const list = card.querySelector('.day-items');
        const items = day.items || day.topics.map((text) => ({ text }));
        items.forEach((item, i) => {
            const key = `${day.day}:${i}`;
            const li = el('li');
            const labelEl = el('label', 'task');
            const box = el('input');
            box.type = 'checkbox';
            box.dataset.key = key;
            box.checked = Boolean(state.done[key]);
            const text = el('span');
            if (item.priority) {
                const dot = el('span', `dot dot-${item.priority}`);
                dot.title = `${item.priority} priority`;
                text.append(dot);
            }
            text.append(item.text);
            if (item.chapter && day.type === 'study') text.append(el('span', 'chapter', item.chapter));
            labelEl.append(box, text);
            li.append(labelEl);
            list.append(li);
        });
        els.scheduleList.append(card);
    });

    els.priorityList.replaceChildren(
        ...plan.priorities.map((p) => el('li', '', `${p.topic} (${p.chapter})`))
    );

    const optional = plan.optional || [];
    els.optionalBox.classList.toggle('hidden', optional.length === 0);
    els.optionalCount.textContent = optional.length;
    els.optionalList.replaceChildren(...optional.map((t) => el('li', '', `${t.topic} (${t.chapter})`)));

    const describe = SOURCE_TEXT[plan.analysis?.source];
    els.summary.textContent =
        `${request.preparationDays} days · target ${request.targetScore}% · ` +
        (describe ? describe(plan.analysis) : '');

    updateProgress();
    show('output');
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
}

// ---- Actions ----

async function generate(event) {
    event.preventDefault();
    hideError();

    const preparationDays = Number(els.days.value);
    const targetScore = Number(els.score.value);
    if (!els.days.value || !Number.isInteger(preparationDays) || preparationDays < 1 || preparationDays > 365) {
        return showError('Days must be a whole number from 1 to 365.', els.days);
    }
    if (!els.score.value || !Number.isInteger(targetScore) || targetScore < 1 || targetScore > 100) {
        return showError('Target score must be a whole number from 1 to 100.', els.score);
    }

    const request = { subject: els.subject.value, preparationDays, targetScore };
    show('loading');
    setBusy(true);
    try {
        const response = await fetch(`${API_BASE}/api/generate-schedule`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(request),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.message || `Server error (${response.status}).`);

        state = { request, plan: data, done: {} };
        saveState(state);
        renderPlan();
    } catch (err) {
        console.error(err);
        show(state ? 'output' : 'initial');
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

function reset() {
    if (state && Object.keys(state.done).length && !confirm('Clear this schedule and your progress?')) return;
    els.form.reset();
    hideError();
    state = null;
    localStorage.removeItem(STORAGE_KEY);
    show('initial');
}

async function checkServer() {
    try {
        const res = await fetch(`${API_BASE}/api/health`);
        const info = await res.json();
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
$('printBtn').addEventListener('click', () => window.print());
$('clearProgressBtn').addEventListener('click', () => {
    if (!state) return;
    state.done = {};
    saveState(state);
    renderPlan();
});
els.scheduleList.addEventListener('change', (e) => {
    const key = e.target.dataset?.key;
    if (!key || !state) return;
    if (e.target.checked) state.done[key] = true;
    else delete state.done[key];
    saveState(state);
    updateProgress();
});

$('currentYear').textContent = new Date().getFullYear();
if (state?.plan?.schedule) {
    els.days.value = state.request.preparationDays;
    els.score.value = state.request.targetScore;
    renderPlan();
}
checkServer();
