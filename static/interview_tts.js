(function (root, factory) {
    const api = factory();
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
    if (root) {
        root.InterviewTTS = api;
    }
})(typeof window !== 'undefined' ? window : globalThis, function () {
    function createInterviewSpeaker(options) {
        const opts = options || {};
        const getWin = () => opts.window || (typeof window !== 'undefined' ? window : null);

        let activeRunId = 0;
        let speaking = false;

        function getSpeechApi() {
            const win = getWin();
            const synth = opts.speechSynthesis || (win && win.speechSynthesis) || null;
            const Utterance =
                opts.SpeechSynthesisUtterance ||
                (win && win.SpeechSynthesisUtterance) ||
                (typeof SpeechSynthesisUtterance !== 'undefined' ? SpeechSynthesisUtterance : null);

            if (
                !synth ||
                typeof synth.speak !== 'function' ||
                typeof synth.cancel !== 'function' ||
                typeof Utterance !== 'function'
            ) {
                return null;
            }
            return { synth, Utterance };
        }

        function isSupported() {
            return getSpeechApi() !== null;
        }

        function extractQuestionTexts(questions) {
            if (!Array.isArray(questions)) return [];
            const texts = [];
            for (const item of questions) {
                const raw =
                    typeof item === 'string'
                        ? item
                        : item && typeof item === 'object' && typeof item.question === 'string'
                          ? item.question
                          : '';
                const trimmed = raw.trim();
                if (trimmed) texts.push(trimmed);
            }
            return texts;
        }

        function selectEnglishVoice(synth) {
            if (!synth || typeof synth.getVoices !== 'function') return null;
            let voices;
            try {
                voices = synth.getVoices();
            } catch (_) {
                return null;
            }
            if (!Array.isArray(voices) || voices.length === 0) return null;
            const englishVoices = voices.filter(
                (v) => v && typeof v.lang === 'string' && /^en(-|_|$)/i.test(v.lang.trim())
            );
            if (englishVoices.length === 0) return null;
            return englishVoices.find((v) => v.default) || englishVoices[0];
        }

        function stop() {
            activeRunId += 1;
            speaking = false;
            const api = getSpeechApi();
            if (!api) return;
            try {
                api.synth.cancel();
            } catch (_) {}
        }

        function speakQuestions(questions) {
            stop();

            const texts = extractQuestionTexts(questions);
            if (texts.length === 0) return false;

            const api = getSpeechApi();
            if (!api) return false;

            const runId = activeRunId;
            speaking = true;
            let index = 0;

            function speakNext() {
                if (runId !== activeRunId) return;
                if (index >= texts.length) {
                    speaking = false;
                    return;
                }

                const text = texts[index];
                index += 1;

                let utterance;
                try {
                    utterance = new api.Utterance(text);
                } catch (_) {
                    speaking = false;
                    return;
                }

                const voice = selectEnglishVoice(api.synth);
                if (voice) {
                    utterance.voice = voice;
                    utterance.lang = voice.lang || 'en-US';
                } else {
                    utterance.lang = 'en-US';
                }

                let settled = false;
                utterance.onend = function () {
                    if (settled || runId !== activeRunId) return;
                    settled = true;
                    speakNext();
                };
                utterance.onerror = function (event) {
                    if (settled || runId !== activeRunId) return;
                    settled = true;
                    const err = event && event.error;
                    if (err === 'canceled' || err === 'interrupted' || err === 'not-allowed') {
                        speaking = false;
                        return;
                    }
                    speakNext();
                };

                try {
                    api.synth.speak(utterance);
                } catch (_) {
                    speaking = false;
                }
            }

            speakNext();
            return true;
        }

        return {
            isSupported,
            isSpeaking: function () {
                return speaking;
            },
            speakQuestions,
            stop,
        };
    }

    const defaultSpeaker = createInterviewSpeaker();

    return {
        createInterviewSpeaker,
        isSupported: defaultSpeaker.isSupported,
        isSpeaking: defaultSpeaker.isSpeaking,
        speakQuestions: defaultSpeaker.speakQuestions,
        stop: defaultSpeaker.stop,
    };
});
