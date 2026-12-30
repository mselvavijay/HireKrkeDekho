import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const InterviewTTS = require('../static/interview_tts.js');

function createMockSpeechEnv({ voices = [], throwOnSpeak = false } = {}) {
    const utterances = [];
    let cancelCount = 0;

    class MockUtterance {
        constructor(text) {
            this.text = text;
            this.lang = '';
            this.voice = null;
            this.onend = null;
            this.onerror = null;
        }
    }

    const speechSynthesis = {
        getVoices() {
            return voices;
        },
        speak(utterance) {
            if (throwOnSpeak) {
                throw new Error('speak failed');
            }
            utterances.push(utterance);
        },
        cancel() {
            cancelCount += 1;
        },
    };

    return {
        speechSynthesis,
        SpeechSynthesisUtterance: MockUtterance,
        utterances,
        getCancelCount: () => cancelCount,
    };
}

function makeQuestions(count = 3) {
    return Array.from({ length: count }, (_, idx) => ({
        slot: idx + 1,
        category: 'Category',
        question: `Question ${idx + 1}?`,
        evaluation_focus: 'Focus',
    }));
}

test('speaks questions sequentially on onend without skipping or repeating', () => {
    const env = createMockSpeechEnv({
        voices: [
            { name: 'French', lang: 'fr-FR', default: true },
            { name: 'English US', lang: 'en-US', default: false },
            { name: 'English IN', lang: 'en-IN', default: true },
        ],
    });
    const speaker = InterviewTTS.createInterviewSpeaker({
        speechSynthesis: env.speechSynthesis,
        SpeechSynthesisUtterance: env.SpeechSynthesisUtterance,
    });

    const started = speaker.speakQuestions(makeQuestions(3));
    assert.equal(started, true);
    assert.equal(speaker.isSpeaking(), true);
    assert.equal(env.utterances.length, 1);
    assert.equal(env.utterances[0].text, 'Question 1?');
    assert.equal(env.utterances[0].voice.name, 'English IN');
    assert.equal(env.utterances[0].lang, 'en-IN');

    // Finish Q1 -> Q2 starts automatically
    env.utterances[0].onend();
    assert.equal(env.utterances.length, 2);
    assert.equal(env.utterances[1].text, 'Question 2?');

    // Duplicate onend on Q1 must not repeat or skip Q2
    env.utterances[0].onend();
    assert.equal(env.utterances.length, 2);

    // Finish Q2 -> Q3 starts automatically
    env.utterances[1].onend();
    assert.equal(env.utterances.length, 3);
    assert.equal(env.utterances[2].text, 'Question 3?');
    assert.equal(speaker.isSpeaking(), true);

    // Finish Q3 -> narration stops cleanly
    env.utterances[2].onend();
    assert.equal(env.utterances.length, 3);
    assert.equal(speaker.isSpeaking(), false);
});

test('handles empty or invalid question lists without errors', () => {
    const env = createMockSpeechEnv();
    const speaker = InterviewTTS.createInterviewSpeaker({
        speechSynthesis: env.speechSynthesis,
        SpeechSynthesisUtterance: env.SpeechSynthesisUtterance,
    });

    for (const emptyInput of [[], null, undefined, [{ question: '   ' }, { question: '' }]]) {
        assert.equal(speaker.speakQuestions(emptyInput), false);
        assert.equal(speaker.isSpeaking(), false);
    }
    assert.equal(env.utterances.length, 0);
});

test('repeated speakQuestions calls cancel previous speech and ignore stale onend callbacks', () => {
    const env = createMockSpeechEnv();
    const speaker = InterviewTTS.createInterviewSpeaker({
        speechSynthesis: env.speechSynthesis,
        SpeechSynthesisUtterance: env.SpeechSynthesisUtterance,
    });

    speaker.speakQuestions(makeQuestions(3));
    assert.equal(env.utterances.length, 1);
    const firstRunQ1 = env.utterances[0];

    // Restart with a new set of questions before Q1 finishes
    speaker.speakQuestions([{ question: 'Fresh Q1?' }, { question: 'Fresh Q2?' }]);
    assert.equal(env.getCancelCount(), 2);
    assert.equal(env.utterances.length, 2);
    assert.equal(env.utterances[1].text, 'Fresh Q1?');

    // Stale onend from cancelled first run must be ignored
    firstRunQ1.onend();
    assert.equal(env.utterances.length, 2);

    // Current run finishes sequentially
    env.utterances[1].onend();
    assert.equal(env.utterances.length, 3);
    assert.equal(env.utterances[2].text, 'Fresh Q2?');
    env.utterances[2].onend();
    assert.equal(speaker.isSpeaking(), false);
});

test('stop cancels active speech and prevents subsequent questions from speaking', () => {
    const env = createMockSpeechEnv();
    const speaker = InterviewTTS.createInterviewSpeaker({
        speechSynthesis: env.speechSynthesis,
        SpeechSynthesisUtterance: env.SpeechSynthesisUtterance,
    });

    speaker.speakQuestions(makeQuestions(3));
    assert.equal(env.utterances.length, 1);
    speaker.stop();

    assert.equal(speaker.isSpeaking(), false);
    assert.equal(env.getCancelCount(), 2);

    // Browser firing canceled onerror or late onend must not advance
    env.utterances[0].onerror({ error: 'canceled' });
    env.utterances[0].onend();
    assert.equal(env.utterances.length, 1);
});

test('handles missing Web Speech API and speech errors gracefully', () => {
    const unsupportedSpeaker = InterviewTTS.createInterviewSpeaker({
        window: {},
    });
    assert.equal(unsupportedSpeaker.isSupported(), false);
    assert.equal(unsupportedSpeaker.speakQuestions(makeQuestions(2)), false);
    assert.doesNotThrow(() => unsupportedSpeaker.stop());

    // Transient speech error on Q1 advances to Q2 without throwing
    const env = createMockSpeechEnv();
    const speaker = InterviewTTS.createInterviewSpeaker({
        speechSynthesis: env.speechSynthesis,
        SpeechSynthesisUtterance: env.SpeechSynthesisUtterance,
    });
    speaker.speakQuestions(makeQuestions(2));
    assert.equal(env.utterances[0].lang, 'en-US');
    env.utterances[0].onerror({ error: 'synthesis-failed' });
    assert.equal(env.utterances.length, 2);
    assert.equal(env.utterances[1].text, 'Question 2?');
    env.utterances[1].onend();
    assert.equal(speaker.isSpeaking(), false);
});

test('app.js integration: Start Mock Interview speaks questions, avoids duplicate speech, and stops on modal close or pagehide', async () => {
    const env = createMockSpeechEnv({
        voices: [{ name: 'English US', lang: 'en-US', default: true }],
    });

    const elements = new Map();
    const makeEl = (id) => {
        if (elements.has(id)) return elements.get(id);
        const listeners = {};
        const el = {
            id,
            hidden: false,
            disabled: false,
            style: {},
            textContent: '',
            value: '',
            files: [],
            className: '',
            classList: {
                _set: new Set(['open']),
                add(c) { this._set.add(c); },
                remove(c) { this._set.delete(c); },
                toggle(c, force) {
                    if (force === undefined) {
                        if (this._set.has(c)) { this._set.delete(c); return false; }
                        this._set.add(c); return true;
                    }
                    if (force) this._set.add(c); else this._set.delete(c);
                    return force;
                },
                contains(c) { return this._set.has(c); },
            },
            setAttribute() {},
            getAttribute() { return null; },
            appendChild() {},
            focus() {},
            querySelector() { return null; },
            getBoundingClientRect() { return { height: 80, top: 0 }; },
            getContext() { return null; },
            addEventListener(type, fn) {
                listeners[type] = listeners[type] || [];
                listeners[type].push(fn);
            },
            async dispatch(type, evt = {}) {
                for (const fn of listeners[type] || []) {
                    await fn(evt);
                }
            },
        };
        elements.set(id, el);
        return el;
    };

    const windowListeners = {};
    const resumeFile = { name: 'candidate_resume.pdf', size: 1024 };
    const resumeInput = makeEl('resume_file_input');
    resumeInput.files = [resumeFile];
    const startBtn = makeEl('start_mock_interview_btn');
    makeEl('resume_upload_btn');
    makeEl('resume_filename');
    makeEl('resume_status');
    makeEl('resume_analysis_panel');
    makeEl('mock_interview_start_controls');
    makeEl('target_role_input');
    makeEl('mock_interview_modal_overlay');

    let fetchCalls = 0;
    const mockFetch = async (url) => {
        if (url === '/interview/upload-resume') {
            fetchCalls += 1;
            return {
                ok: true,
                status: 200,
                async json() {
                    return {
                        status: 'valid',
                        candidate_category: 'Fresher',
                        graduation_year: 2026,
                        skills: { programming_languages: ['Python'], frameworks: [], tools_and_libraries: [], concepts: [] },
                        experience: [],
                        projects: [],
                        achievements: [],
                        interview_context: { experience_level: 'Entry Level', primary_domains: [], strongest_skills: [], interview_focus: [] },
                        interview_questions: [
                            { slot: 1, category: 'Intro', question: 'Tell me about yourself.' },
                            { slot: 2, category: 'Tech', question: 'Explain Python decorators.' },
                        ],
                    };
                },
            };
        }
        return { ok: true, status: 200, async json() { return {}; } };
    };

    const context = {
        console,
        setTimeout,
        clearTimeout,
        setInterval,
        clearInterval,
        requestAnimationFrame() { return 0; },
        FormData: class { append() {} },
        localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
        sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
        fetch: mockFetch,
        speechSynthesis: env.speechSynthesis,
        SpeechSynthesisUtterance: env.SpeechSynthesisUtterance,
        stagedResumeFile: null,
        lastExtractedFile: null,
        location: { pathname: '/mock-interview', hash: '', search: '', hostname: 'localhost' },
        history: {},
        document: {
            body: { style: {}, classList: { add() {}, remove() {} }, prepend() {} },
            getElementById: (id) => makeEl(id),
            querySelector: () => null,
            querySelectorAll: () => [],
            createElement: () => makeEl(`anon_${Math.random()}`),
            addEventListener() {},
            removeEventListener() {},
        },
        window: null,
    };
    context.window = context;
    context.addEventListener = (type, fn) => {
        windowListeners[type] = windowListeners[type] || [];
        windowListeners[type].push(fn);
    };

    const ttsJsCode = fs.readFileSync(new URL('../static/interview_tts.js', import.meta.url), 'utf8');
    const appJsCode = fs.readFileSync(new URL('../static/app.js', import.meta.url), 'utf8');
    vm.runInNewContext(ttsJsCode, context);
    vm.runInNewContext(appJsCode, context);

    // Trigger DOMContentLoaded to wire mock interview handlers
    for (const fn of windowListeners.DOMContentLoaded || []) {
        await fn();
    }

    // Simulate user selecting a resume file, then clicking Start Mock Interview
    await resumeInput.dispatch('change');
    await startBtn.dispatch('click');
    assert.equal(fetchCalls, 1, `Expected fetch to be called, status="${makeEl('resume_status').textContent}"`);
    assert.equal(env.utterances.length, 1);
    assert.equal(env.utterances[0].text, 'Tell me about yourself.');

    // Orb starts visible in idle state until utterance.onstart fires, then becomes active
    const orbWrap = makeEl('hira_tts_orb_wrap');
    const orbLabel = makeEl('hira_tts_orb_label');
    const qBadge = makeEl('hira_tts_question_badge');
    const qListEl = makeEl('resume_interview_questions_list');
    assert.equal(orbWrap.hidden, false);
    assert.equal(orbWrap.classList.contains('is-speaking'), false);
    assert.equal(orbLabel.textContent, 'Waiting for next question...');
    env.utterances[0].onstart();
    assert.equal(orbWrap.classList.contains('is-speaking'), true);
    assert.equal(orbLabel.textContent, 'Hira is speaking...');
    assert.equal(qBadge.textContent, 'Question 1 of 2');
    assert.equal(qBadge.hidden, false);
    assert.equal(qListEl.classList.contains('has-active-question'), true);

    // Repeated Start click with same file -> does not re-fetch or create duplicate speech
    await startBtn.dispatch('click');
    assert.equal(fetchCalls, 1, `Expected fetch to be called, status="${makeEl('resume_status').textContent}"`);
    assert.equal(env.utterances.length, 1);

    // Q1 finishes -> orb returns to idle during pause, Q2 queued, then Q2 onstart activates orb again
    env.utterances[0].onend();
    assert.equal(orbWrap.hidden, false);
    assert.equal(orbWrap.classList.contains('is-speaking'), false);
    assert.equal(orbLabel.textContent, 'Waiting for next question...');
    assert.equal(qListEl.classList.contains('has-active-question'), false);
    assert.equal(env.utterances.length, 2);
    assert.equal(env.utterances[1].text, 'Explain Python decorators.');
    env.utterances[1].onstart();
    assert.equal(orbWrap.classList.contains('is-speaking'), true);
    assert.equal(qBadge.textContent, 'Question 2 of 2');
    assert.equal(qListEl.classList.contains('has-active-question'), true);

    // Closing the modal stops speech and hides the orb
    const cancelsBeforeClose = env.getCancelCount();
    context.closeMockInterviewModal();
    assert.equal(env.getCancelCount(), cancelsBeforeClose + 1);
    assert.equal(context.InterviewTTS.isSpeaking(), false);
    assert.equal(orbWrap.hidden, true);
    assert.equal(orbWrap.classList.contains('is-speaking'), false);
    assert.equal(qBadge.hidden, true);
    assert.equal(qListEl.classList.contains('has-active-question'), false);

    // Leaving page (pagehide) also calls stop
    const cancelsBeforeLeave = env.getCancelCount();
    for (const fn of windowListeners.pagehide || []) {
        fn();
    }
    assert.equal(env.getCancelCount(), cancelsBeforeLeave + 1);
});

test('lifecycle callbacks fire in order for completion, stop, and errors', () => {
    const env = createMockSpeechEnv();
    const speaker = InterviewTTS.createInterviewSpeaker({
        speechSynthesis: env.speechSynthesis,
        SpeechSynthesisUtterance: env.SpeechSynthesisUtterance,
    });

    const events = [];
    const callbacks = {
        onStart: (p) => events.push(['start', p.total]),
        onQuestionStart: (p) => events.push(['qStart', p.index]),
        onQuestionEnd: (p) => events.push(['qEnd', p.index]),
        onEnd: (p) => events.push(['end', p.reason]),
    };

    // Normal completion across 2 questions
    speaker.speakQuestions(makeQuestions(2), callbacks);
    env.utterances[0].onstart();
    env.utterances[0].onend();
    env.utterances[1].onstart();
    env.utterances[1].onend();
    assert.deepEqual(events, [
        ['start', 2],
        ['qStart', 0],
        ['qEnd', 0],
        ['qStart', 1],
        ['qEnd', 1],
        ['end', 'completed'],
    ]);

    // Stop mid-speech
    events.length = 0;
    speaker.speakQuestions(makeQuestions(2), callbacks);
    env.utterances[2].onstart();
    speaker.stop();
    assert.deepEqual(events, [
        ['start', 2],
        ['qStart', 0],
        ['end', 'stopped'],
    ]);

    // Fatal error ('canceled')
    events.length = 0;
    speaker.speakQuestions(makeQuestions(2), callbacks);
    env.utterances[3].onstart();
    env.utterances[3].onerror({ error: 'canceled' });
    assert.deepEqual(events, [
        ['start', 2],
        ['qStart', 0],
        ['qEnd', 0],
        ['end', 'canceled'],
    ]);
});
