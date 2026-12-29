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
        let activeCallbacks = null;

        function emitCallback(callbacks, name, payload) {
            if (!callbacks || typeof callbacks[name] !== 'function') return;
            try {
                callbacks[name](payload);
            } catch (_) {}
        }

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
            const wasSpeaking = speaking;
            const prevCallbacks = activeCallbacks;
            activeRunId += 1;
            speaking = false;
            activeCallbacks = null;
            const api = getSpeechApi();
            if (api) {
                try {
                    api.synth.cancel();
                } catch (_) {}
            }
            if (wasSpeaking) {
                emitCallback(prevCallbacks, 'onEnd', { reason: 'stopped' });
            }
        }

        function speakQuestions(questions, callbacks) {
            stop();

            const texts = extractQuestionTexts(questions);
            if (texts.length === 0) return false;

            const api = getSpeechApi();
            if (!api) return false;

            const runId = activeRunId;
            const runCallbacks = callbacks && typeof callbacks === 'object' ? callbacks : null;
            activeCallbacks = runCallbacks;
            speaking = true;
            let index = 0;

            function finishRun(reason) {
                if (runId !== activeRunId) return;
                speaking = false;
                if (activeCallbacks === runCallbacks) {
                    activeCallbacks = null;
                }
                emitCallback(runCallbacks, 'onEnd', { reason });
            }

            emitCallback(runCallbacks, 'onStart', { total: texts.length });

            function speakNext() {
                if (runId !== activeRunId) return;
                if (index >= texts.length) {
                    finishRun('completed');
                    return;
                }

                const currentIndex = index;
                const text = texts[index];
                index += 1;

                let utterance;
                try {
                    utterance = new api.Utterance(text);
                } catch (_) {
                    finishRun('error');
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
                utterance.onstart = function () {
                    if (settled || runId !== activeRunId) return;
                    emitCallback(runCallbacks, 'onQuestionStart', {
                        index: currentIndex,
                        total: texts.length,
                        text,
                    });
                };
                utterance.onend = function () {
                    if (settled || runId !== activeRunId) return;
                    settled = true;
                    emitCallback(runCallbacks, 'onQuestionEnd', {
                        index: currentIndex,
                        total: texts.length,
                        text,
                    });
                    speakNext();
                };
                utterance.onerror = function (event) {
                    if (settled || runId !== activeRunId) return;
                    settled = true;
                    emitCallback(runCallbacks, 'onQuestionEnd', {
                        index: currentIndex,
                        total: texts.length,
                        text,
                    });
                    const err = event && event.error;
                    if (err === 'canceled' || err === 'interrupted' || err === 'not-allowed') {
                        finishRun(err);
                        return;
                    }
                    speakNext();
                };

                try {
                    api.synth.speak(utterance);
                } catch (_) {
                    finishRun('error');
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
