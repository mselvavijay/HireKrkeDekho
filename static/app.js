let currentUserId = localStorage.getItem('career_bot_user_id') || null;
        let currentUserToken = localStorage.getItem('career_bot_token') || null;
        let currentSessionId = localStorage.getItem('career_bot_session_id') || null;
        let currentUserData = null;
        let googleClientId = "";
        let googleIdentityInitialized = false;
        let _googleButtonRendered = false;
        let pendingAuthAction = null;
        /* ===== JOB CARDS PAGINATION STATE ===== */
        // Client-side pagination: 4 shown initially, then +2, then +2, then cute limit message.
        // All jobs from the AI response are stored; NO extra API calls are made.
        const _jobRegistry = {};          // jobId -> job object (for roadmap lookups)
        let _jobPageState = {
            allJobs: [],       // all jobs in the current response batch
            visibleCount: 0,   // how many cards are currently visible
            gridEl: null,      // DOM reference to .job-cards-grid for this batch
            footerEl: null,    // DOM reference to the footer slot for this batch
            sessionTotal: 0,   // cumulative displayed cards in this page session
        };
        const JOB_PAGE_INITIAL = 4;
        const JOB_PAGE_STEP    = 2;
        const JOB_PAGE_MAX     = 8;   // 4 + 2 + 2 = maximum before limit message

        function getAuthHeaders() {
            const headers = { 'Content-Type': 'application/json' };
            if (currentUserToken) {
                headers['Authorization'] = `Bearer ${currentUserToken}`;
            }
            return headers;
        }

        let renderedQuestionCards = [];

        function setActiveInterviewQuestionCard(activeIndex) {
            const qListEl = document.getElementById('resume_interview_questions_list');
            const hasActive = typeof activeIndex === 'number' && activeIndex >= 0 && activeIndex < renderedQuestionCards.length;
            if (qListEl && qListEl.classList) {
                qListEl.classList.toggle('has-active-question', hasActive);
            }
            renderedQuestionCards.forEach((card, idx) => {
                if (card && card.classList) {
                    card.classList.toggle('is-active-question', hasActive && idx === activeIndex);
                }
            });
        }

        function setHiraTtsOrbState(state, info) {
            const orbWrap = document.getElementById('hira_tts_orb_wrap');
            const orbLabel = document.getElementById('hira_tts_orb_label');
            const qBadge = document.getElementById('hira_tts_question_badge');
            if (!orbWrap) return;
            if (state === 'speaking') {
                orbWrap.hidden = false;
                orbWrap.classList.add('is-speaking');
                const hasCounts = info && typeof info.index === 'number' && typeof info.total === 'number' && info.total > 0;
                if (qBadge) {
                    if (hasCounts) {
                        qBadge.textContent = `Question ${info.index + 1} of ${info.total}`;
                        qBadge.hidden = false;
                    } else {
                        qBadge.textContent = '';
                        qBadge.hidden = true;
                    }
                }
                if (orbLabel) {
                    orbLabel.textContent = 'Hira is speaking...';
                }
                setActiveInterviewQuestionCard(hasCounts ? info.index : -1);
            } else if (state === 'idle') {
                orbWrap.hidden = false;
                orbWrap.classList.remove('is-speaking');
                if (orbLabel) {
                    orbLabel.textContent = 'Waiting for next question...';
                }
                setActiveInterviewQuestionCard(-1);
            } else {
                orbWrap.classList.remove('is-speaking');
                orbWrap.hidden = true;
                if (qBadge) {
                    qBadge.textContent = '';
                    qBadge.hidden = true;
                }
                setActiveInterviewQuestionCard(-1);
            }
        }

        function speakInterviewQuestionsWithOrb(questions) {
            if (!window.InterviewTTS || typeof window.InterviewTTS.speakQuestions !== 'function') {
                return false;
            }
            return window.InterviewTTS.speakQuestions(questions, {
                onStart: () => setHiraTtsOrbState('idle'),
                onQuestionStart: (info) => setHiraTtsOrbState('speaking', info),
                onQuestionEnd: () => setHiraTtsOrbState('idle'),
                onEnd: () => setHiraTtsOrbState('hidden'),
            });
        }

        function stopMockInterviewSpeech() {
            if (window.InterviewTTS && typeof window.InterviewTTS.stop === 'function') {
                window.InterviewTTS.stop();
            }
            setHiraTtsOrbState('hidden');
        }

        window.addEventListener('DOMContentLoaded', async () => {
            _restoreAdvisorContextFromCache();
            const cachedName = localStorage.getItem('career_bot_user_name');
            if (localStorage.getItem('career_bot_token') && cachedName) {
                const sn = document.getElementById('sidebar_user_name');
                const si = document.getElementById('sidebar_user_initials');
                const ss = document.getElementById('sidebar_user_sub');
                if (sn) sn.textContent = cachedName;
                if (si) si.textContent = cachedName.split(/\s+/).map(w => w[0]).join('').slice(0, 2).toUpperCase();
                if (ss) ss.textContent = 'Profile synced';
            }

            // Upper nav sliding pill indicator
            const navEl = document.getElementById('site_nav_links');
            const indicator = navEl?.querySelector('.nav-pill-indicator');
            const headerEl = document.querySelector('.site-header');
            const lockableNavTargets = new Set(['#how_it_works', '#ai_race']);
            const clearNavLock = () => {
                sessionStorage.removeItem('hkd_nav_locked');
                headerEl?.classList.remove('nav-locked');
            };
            const releaseNavLockOnManualScroll = () => {
                if (headerEl?.classList.contains('nav-locked')) clearNavLock();
            };
            const moveNavPill = (el) => {
                if (!indicator || !el) return;
                indicator.style.width = el.offsetWidth + 'px';
                indicator.style.transform = `translateX(${el.offsetLeft}px)`;
            };
            if (navEl && indicator) {
                const pills = navEl.querySelectorAll('.tabs-pill');
                if (window.location.pathname === '/' && !window.location.hash) {
                    sessionStorage.setItem('hkd_active_nav', '/');
                }
                const savedHref = sessionStorage.getItem('hkd_active_nav');
                const savedPill = [...pills].find(link => link.getAttribute('href') === savedHref);
                if (savedPill) {
                    pills.forEach(link => link.classList.toggle('active', link === savedPill));
                }
                if (sessionStorage.getItem('hkd_nav_locked') === '1' && lockableNavTargets.has(window.location.hash)) {
                    headerEl?.classList.add('nav-locked');
                }
                const getActive = () => navEl.querySelector('.tabs-pill.active') || pills[0];
                requestAnimationFrame(() => moveNavPill(getActive()));
                window.addEventListener('load', () => moveNavPill(getActive()));
                pills.forEach(link => {
                    link.addEventListener('mouseenter', () => moveNavPill(link));
                    link.addEventListener('focus', () => moveNavPill(link));
                    link.addEventListener('click', () => {
                        pills.forEach(l => l.classList.remove('active'));
                        link.classList.add('active');
                        const href = link.getAttribute('href');
                        sessionStorage.setItem('hkd_active_nav', href);
                        if (lockableNavTargets.has(href)) {
                            sessionStorage.setItem('hkd_nav_locked', '1');
                            headerEl?.classList.add('nav-locked');
                        } else {
                            clearNavLock();
                        }
                        moveNavPill(link);
                    });
                });
                navEl.addEventListener('mouseleave', () => moveNavPill(getActive()));
                navEl.addEventListener('focusout', (e) => {
                    if (!navEl.contains(e.relatedTarget)) moveNavPill(getActive());
                });
                window.addEventListener('resize', () => moveNavPill(getActive()));
                window.addEventListener('wheel', releaseNavLockOnManualScroll, { passive: true });
                window.addEventListener('touchstart', releaseNavLockOnManualScroll, { passive: true });
                window.addEventListener('keydown', (event) => {
                    if (['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Home', 'End', ' '].includes(event.key)) {
                        releaseNavLockOnManualScroll();
                    }
                });
            }

            // Scroll-shrink header
            const hdr = document.querySelector('.site-header');
            if (hdr) {
                const onScroll = () => hdr.classList.toggle('scrolled', window.scrollY > 40);
                window.addEventListener('scroll', onScroll, { passive: true });
                onScroll();
            }

            // Instant synchronous session restoration from localStorage (No delay / flicker)
            const storedName = localStorage.getItem('career_bot_user_name');
            const storedEmail = localStorage.getItem('career_bot_user_email');
            const storedPic = localStorage.getItem('career_bot_user_pic');
            if (currentUserId && (storedName || storedEmail)) {
                renderUserAccountBadge({
                    id: currentUserId,
                    name: storedName || 'Candidate',
                    email: storedEmail || '',
                    picture_url: storedPic || ''
                });
            }

            initializeAuth(); // Non-blocking background auth initialization

            const isConsultation = window.location.pathname === '/consultation';
            if (isConsultation) {
                openConsultation();
                if (currentUserId) {
                    const parallel = [loadSessions(), loadUserProfile()];
                    if (currentSessionId) parallel.push(loadSessionMessages(currentSessionId));
                    await Promise.allSettled(parallel);
                }
            } else if (currentUserId) {
                // Background profile sync for account badge on main page (does not block or load chat history)
                loadUserProfile();
            }

        // Resume upload handler with UI feedback
        const resumeBtn = document.getElementById('resume_upload_btn');
        const startMockInterviewBtn = document.getElementById('start_mock_interview_btn');
        const resumeInput = document.getElementById('resume_file_input');
        const resumeDropzone = document.querySelector('.resume-file-dropzone');
        const resumeUploadBox = document.querySelector('.resume-upload-box');
        const resumeFilenameEl = document.getElementById('resume_filename');
        const resumeStatusEl = document.getElementById('resume_status');
        const resumeAnalysisPanel = document.getElementById('resume_analysis_panel');
        const startControlsEl = document.getElementById('mock_interview_start_controls');
        const targetRoleInput = document.getElementById('target_role_input');
        // const startMockInterviewBtn = document.getElementById('start_mock_interview_btn');
        const ALLOWED_RESUME_EXTENSIONS = new Set(['pdf', 'docx', 'txt']);
        const MAX_RESUME_SIZE = 5 * 1024 * 1024;
        let selectedResumeFile = null;
        let stagedResumeFile = null;
        let lastExtractedFile = null;
        let selectedTargetRole = '';
        let isResumeUploading = false;

        window.addEventListener('hkd:resume-state-reset', () => {
            selectedResumeFile = null;
            stagedResumeFile = null;
            lastExtractedFile = null;
            selectedTargetRole = '';
        });

        function setTextField(elId, value, fallback = 'Not specified') {
            const el = document.getElementById(elId);
            if (!el) return;
            const hasValue = value !== undefined && value !== null && String(value).trim() !== '';
            el.textContent = hasValue ? String(value).trim() : fallback;
        }

        function cleanStringArray(items) {
            if (!Array.isArray(items)) return [];
            return items
                .filter((s) => typeof s === 'string' && s.trim() !== '')
                .map((s) => s.trim());
        }

        function renderSkillChips(containerId, emptyId, skills, chipClass) {
            const container = document.getElementById(containerId);
            const emptyEl = document.getElementById(emptyId);
            if (!container) return;
            container.textContent = '';
            const list = cleanStringArray(skills);
            if (list.length > 0) {
                list.forEach((skill) => {
                    const chip = document.createElement('span');
                    chip.className = chipClass ? `resume-skill-chip ${chipClass}` : 'resume-skill-chip';
                    chip.textContent = skill;
                    container.appendChild(chip);
                });
                if (emptyEl) emptyEl.hidden = true;
            } else if (emptyEl) {
                emptyEl.hidden = false;
            }
        }

        function appendSubblockList(card, labelText, items, emptyText) {
            const list = cleanStringArray(items);
            const block = document.createElement('div');
            block.className = 'resume-subblock';
            const label = document.createElement('div');
            label.className = 'resume-subblock-label';
            label.textContent = labelText;
            block.appendChild(label);
            if (list.length > 0) {
                const ul = document.createElement('ul');
                ul.className = 'resume-evidence-list';
                list.forEach((text) => {
                    const li = document.createElement('li');
                    li.textContent = text;
                    ul.appendChild(li);
                });
                block.appendChild(ul);
            } else {
                const empty = document.createElement('p');
                empty.className = 'resume-empty-note';
                empty.textContent = emptyText;
                block.appendChild(empty);
            }
            card.appendChild(block);
        }

        function appendSubblockChips(card, labelText, items, emptyText, chipClass) {
            const list = cleanStringArray(items);
            const block = document.createElement('div');
            block.className = 'resume-subblock';
            const label = document.createElement('div');
            label.className = 'resume-subblock-label';
            label.textContent = labelText;
            block.appendChild(label);
            if (list.length > 0) {
                const chips = document.createElement('div');
                chips.className = 'resume-skill-chips';
                list.forEach((val) => {
                    const chip = document.createElement('span');
                    chip.className = chipClass ? `resume-skill-chip ${chipClass}` : 'resume-skill-chip';
                    chip.textContent = val;
                    chips.appendChild(chip);
                });
                block.appendChild(chips);
            } else {
                const empty = document.createElement('p');
                empty.className = 'resume-empty-note';
                empty.textContent = emptyText;
                block.appendChild(empty);
            }
            card.appendChild(block);
        }

       function resetResumeResults() {
        if (resumeAnalysisPanel) {
            resumeAnalysisPanel.hidden = true;
        }
        const targetRoleRow = document.getElementById('resume_target_role_row');
        const targetRoleEl = document.getElementById('resume_target_role');
        if (targetRoleRow) targetRoleRow.hidden = true;
        if (targetRoleEl) targetRoleEl.textContent = '';
        const qSectionEl = document.getElementById('resume_interview_questions_section');
        const qListEl = document.getElementById('resume_interview_questions_list');
        const qEmptyEl = document.getElementById('resume_interview_questions_empty');
        if (qSectionEl) qSectionEl.hidden = false;
        if (qListEl) {
            qListEl.textContent = '';
            qListEl.hidden = true;
        }
        if (qEmptyEl) qEmptyEl.hidden = true;
    }

        resetResumeResults();
        if (startControlsEl) startControlsEl.hidden = true;

        function renderResumeAnalysis(data) {
            if (!resumeAnalysisPanel || !data || typeof data !== 'object') return;

            // A. Candidate Information
            const validationLabel = typeof data.status === 'string' && data.status.trim()
                ? data.status.trim().toUpperCase()
                : 'UNKNOWN';
            setTextField('resume_meta_validation', validationLabel);
            setTextField('resume_candidate_category', data.candidate_category);
            setTextField(
                'resume_graduation_year',
                typeof data.graduation_year === 'number' && Number.isFinite(data.graduation_year)
                    ? data.graduation_year
                    : null
            );
            const targetRoleRow = document.getElementById('resume_target_role_row');
            const targetRoleEl = document.getElementById('resume_target_role');
            const targetRoleValue = typeof data.target_role === 'string' ? data.target_role.trim() : '';
            if (targetRoleRow) {
                targetRoleRow.hidden = !targetRoleValue;
            }
            if (targetRoleValue) {
                setTextField('resume_target_role', targetRoleValue);
            } else if (targetRoleEl) {
                targetRoleEl.textContent = '';
            }

            // B. Skills
            const skills = data.skills && typeof data.skills === 'object' ? data.skills : {};
            renderSkillChips('resume_skills_languages', 'resume_skills_languages_empty', skills.programming_languages, '');
            renderSkillChips('resume_skills_frameworks', 'resume_skills_frameworks_empty', skills.frameworks, '');
            renderSkillChips('resume_skills_tools', 'resume_skills_tools_empty', skills.tools_and_libraries, '');
            renderSkillChips('resume_skills_concepts', 'resume_skills_concepts_empty', skills.concepts, '');

            // C. Experience
            const expListEl = document.getElementById('resume_experience_list');
            const expEmptyEl = document.getElementById('resume_experience_empty');
            if (expListEl) {
                expListEl.textContent = '';
                const experiences = Array.isArray(data.experience)
                    ? data.experience.filter((item) => item && typeof item === 'object')
                    : [];
                if (experiences.length > 0) {
                    experiences.forEach((item) => {
                        const card = document.createElement('div');
                        card.className = 'resume-record-card';

                        const header = document.createElement('div');
                        header.className = 'resume-record-header';
                        const title = document.createElement('span');
                        title.className = 'resume-record-title';
                        const role = typeof item.role === 'string' && item.role.trim() ? item.role.trim() : 'Role not specified';
                        const company = typeof item.company === 'string' && item.company.trim() ? item.company.trim() : 'Company not specified';
                        title.textContent = `${role} — ${company}`;
                        const meta = document.createElement('span');
                        meta.className = 'resume-record-meta';
                        meta.textContent = typeof item.duration === 'string' && item.duration.trim() ? item.duration.trim() : 'Duration not specified';
                        header.appendChild(title);
                        header.appendChild(meta);
                        card.appendChild(header);

                        if (item.needs_review === true) {
                            const reviewBox = document.createElement('div');
                            reviewBox.className = 'resume-record-review';

                            const reviewBadge = document.createElement('div');
                            reviewBadge.className = 'resume-record-review-badge';
                            reviewBadge.textContent = '\u26A0 Needs Review';
                            reviewBox.appendChild(reviewBadge);

                            if (typeof item.review_reason === 'string' && item.review_reason.trim()) {
                                const reviewReason = document.createElement('div');
                                reviewReason.className = 'resume-record-review-reason';
                                reviewReason.textContent = item.review_reason.trim();
                                reviewBox.appendChild(reviewReason);
                            }

                            card.appendChild(reviewBox);
                        }

                        appendSubblockList(card, 'Responsibilities', item.responsibilities, 'No responsibilities listed.');
                        appendSubblockChips(card, 'Technologies', item.technologies, 'No technologies listed.', '');
                        appendSubblockList(card, 'Metrics', item.metrics, 'No metrics reported.');
                        expListEl.appendChild(card);
                    });
                    expListEl.hidden = false;
                    if (expEmptyEl) expEmptyEl.hidden = true;
                } else {
                    expListEl.hidden = true;
                    if (expEmptyEl) expEmptyEl.hidden = false;
                }
            }

            // D. Projects
            const projListEl = document.getElementById('resume_projects_list');
            const projEmptyEl = document.getElementById('resume_projects_empty');
            if (projListEl) {
                projListEl.textContent = '';
                const projects = Array.isArray(data.projects)
                    ? data.projects.filter((item) => item && typeof item === 'object')
                    : [];
                if (projects.length > 0) {
                    projects.forEach((item) => {
                        const card = document.createElement('div');
                        card.className = 'resume-record-card';

                        const header = document.createElement('div');
                        header.className = 'resume-record-header';
                        const title = document.createElement('span');
                        title.className = 'resume-record-title';
                        title.textContent = typeof item.name === 'string' && item.name.trim() ? item.name.trim() : 'Untitled Project';
                        header.appendChild(title);
                        card.appendChild(header);

                        appendSubblockChips(card, 'Technologies', item.technologies, 'No technologies listed.', 'resume-skill-chip--project');
                        appendSubblockList(card, 'Contributions', item.contributions, 'No contributions listed.');
                        appendSubblockList(card, 'Metrics', item.metrics, 'No metrics reported.');
                        projListEl.appendChild(card);
                    });
                    projListEl.hidden = false;
                    if (projEmptyEl) projEmptyEl.hidden = true;
                } else {
                    projListEl.hidden = true;
                    if (projEmptyEl) projEmptyEl.hidden = false;
                }
            }

            // E. Achievements
            const achListEl = document.getElementById('resume_achievements_list');
            const achEmptyEl = document.getElementById('resume_achievements_empty');
            if (achListEl) {
                achListEl.textContent = '';
                const achievements = cleanStringArray(data.achievements);
                if (achievements.length > 0) {
                    achievements.forEach((ach) => {
                        const li = document.createElement('li');
                        li.textContent = ach;
                        achListEl.appendChild(li);
                    });
                    achListEl.hidden = false;
                    if (achEmptyEl) achEmptyEl.hidden = true;
                } else {
                    achListEl.hidden = true;
                    if (achEmptyEl) achEmptyEl.hidden = false;
                }
            }

            // F. Interview Context
            const ctx = data.interview_context && typeof data.interview_context === 'object' ? data.interview_context : {};
            setTextField('resume_ctx_experience_level', ctx.experience_level);
            renderSkillChips('resume_ctx_primary_domains', 'resume_ctx_primary_domains_empty', ctx.primary_domains, '');
            renderSkillChips('resume_ctx_strongest_skills', 'resume_ctx_strongest_skills_empty', ctx.strongest_skills, '');
            renderSkillChips('resume_ctx_interview_focus', 'resume_ctx_interview_focus_empty', ctx.interview_focus, 'resume-skill-chip--project');

            // G. Interview Questions
            const qSectionEl = document.getElementById('resume_interview_questions_section');
            const qListEl = document.getElementById('resume_interview_questions_list');
            const qEmptyEl = document.getElementById('resume_interview_questions_empty');
            const isInvalidStatus = typeof data.status === 'string' && data.status.trim().toLowerCase() === 'invalid';
            renderedQuestionCards = [];
            if (qListEl) {
                qListEl.textContent = '';
                qListEl.hidden = true;
                if (qListEl.classList) {
                    qListEl.classList.remove('has-active-question');
                }
            }
            if (qEmptyEl) {
                qEmptyEl.hidden = true;
            }
            if (qSectionEl) {
                qSectionEl.hidden = isInvalidStatus;
            }
            if (!isInvalidStatus && qListEl) {
                const rawQuestions = Array.isArray(data.interview_questions) ? data.interview_questions : [];
                const validQuestions = rawQuestions.filter(
                    (item) => item && typeof item === 'object' && typeof item.question === 'string' && item.question.trim() !== ''
                );
                if (validQuestions.length > 0) {
                    validQuestions.forEach((item, idx) => {
                        const card = document.createElement('div');
                        card.className = 'resume-record-card resume-question-card';

                        const header = document.createElement('div');
                        header.className = 'resume-record-header';

                        const title = document.createElement('span');
                        title.className = 'resume-record-title';
                        const slotNum = typeof item.slot === 'number' && Number.isFinite(item.slot) ? item.slot : idx + 1;
                        title.textContent = `Question ${slotNum}`;
                        header.appendChild(title);

                        if (typeof item.category === 'string' && item.category.trim() !== '') {
                            const badge = document.createElement('span');
                            badge.className = 'resume-category-badge';
                            badge.textContent = item.category.trim();
                            header.appendChild(badge);
                        }

                        card.appendChild(header);

                        const qText = document.createElement('p');
                        qText.style.margin = '0';
                        qText.style.fontSize = '0.85rem';
                        qText.style.lineHeight = '1.5';
                        qText.textContent = item.question.trim();
                        card.appendChild(qText);

                        qListEl.appendChild(card);
                        renderedQuestionCards.push(card);
                    });
                    qListEl.hidden = false;
                } else if (qEmptyEl) {
                    qEmptyEl.hidden = false;
                }
            }

            resumeAnalysisPanel.hidden = false;
        }

        function validateResumeFile(file) {
            if (!file) return 'Please select a resume file to upload.';
            const name = file.name || '';
            const ext = name.includes('.') ? name.split('.').pop().toLowerCase() : '';
            if (!ALLOWED_RESUME_EXTENSIONS.has(ext)) {
                return 'Unsupported file format. Please upload a PDF, DOCX, or TXT file.';
            }
            if (file.size === 0) {
                return 'Selected file is empty.';
            }
            if (file.size > MAX_RESUME_SIZE) {
                return 'File size exceeds the 5 MB limit.';
            }
            return null;
        }

        function setResumeStatus(message, type) {
            if (!resumeStatusEl) return;
            resumeStatusEl.textContent = message || '';
            resumeStatusEl.className = 'resume-status';
            if (type === 'error') resumeStatusEl.classList.add('is-error');
            else if (type === 'success') resumeStatusEl.classList.add('is-success');
        }

        function handleResumeFileSelection(file) {
            stopMockInterviewSpeech();
            setResumeStatus('', null);
            resetResumeResults();
            if (startControlsEl) startControlsEl.hidden = true;
            if (!file) {
                selectedResumeFile = null;
                stagedResumeFile = null;
                lastExtractedFile = null;
                if (resumeFilenameEl) resumeFilenameEl.textContent = 'No file selected';
                return false;
            }
            if (resumeFilenameEl) resumeFilenameEl.textContent = file.name;
            const validationError = validateResumeFile(file);
            if (validationError) {
                selectedResumeFile = null;
                stagedResumeFile = null;
                lastExtractedFile = null;
                if (resumeInput) resumeInput.value = '';
                setResumeStatus(validationError, 'error');
                return false;
            }
            selectedResumeFile = file;
            lastExtractedFile = null;
            selectedTargetRole = '';
            if (stagedResumeFile !== null) {
                stagedResumeFile = file;
            }
            if (resumeInput && typeof DataTransfer !== 'undefined') {
                try {
                    const dt = new DataTransfer();
                    dt.items.add(file);
                    resumeInput.files = dt.files;
                } catch (_) {}
            }
            return true;
        }

        if (resumeInput && resumeFilenameEl) {
            resumeInput.addEventListener('change', () => {
                handleResumeFileSelection(resumeInput.files[0] || null);
            });
        }

        if (resumeDropzone) {
            let dragDepth = 0;
            const setDragState = (active) => {
                resumeDropzone.classList.toggle('is-dragover', active);
                if (resumeUploadBox) resumeUploadBox.classList.toggle('is-dragover', active);
            };
            resumeDropzone.addEventListener('dragenter', (e) => {
                e.preventDefault();
                e.stopPropagation();
                dragDepth += 1;
                setDragState(true);
            });
            resumeDropzone.addEventListener('dragover', (e) => {
                e.preventDefault();
                e.stopPropagation();
                if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
                setDragState(true);
            });
            resumeDropzone.addEventListener('dragleave', (e) => {
                e.preventDefault();
                e.stopPropagation();
                dragDepth = Math.max(0, dragDepth - 1);
                if (dragDepth === 0) setDragState(false);
            });
            resumeDropzone.addEventListener('drop', (e) => {
                e.preventDefault();
                e.stopPropagation();
                dragDepth = 0;
                setDragState(false);
                const file = e.dataTransfer && e.dataTransfer.files ? e.dataTransfer.files[0] : null;
                if (file) handleResumeFileSelection(file);
            });
        }

        // Prevent accidental browser navigation when dropping files outside the dropzone while modal is open
        ['dragover', 'drop'].forEach((evtName) => {
            window.addEventListener(evtName, (e) => {
                const overlay = document.getElementById('mock_interview_modal_overlay');
                if (overlay && overlay.classList.contains('open')) {
                    e.preventDefault();
                }
            });
        });

           
        if (resumeBtn && resumeInput) {
            resumeBtn.addEventListener('click', () => {
                if (isResumeUploading) return;
                setResumeStatus('', null);
                resetResumeResults();
                lastExtractedFile = null;
                selectedTargetRole = '';
                const file = selectedResumeFile || (resumeInput.files && resumeInput.files[0]) || null;
                const validationError = validateResumeFile(file);
                if (validationError) {
                    if (startControlsEl) startControlsEl.hidden = true;
                    setResumeStatus(validationError, 'error');
                    return;
                }
                selectedResumeFile = file;
                if (resumeFilenameEl) resumeFilenameEl.textContent = file.name;
                if (startControlsEl) startControlsEl.hidden = false;
                setResumeStatus(`Selected "${file.name}". Optionally enter a target role and click Start Mock Interview.`, 'success');
            });
        }

        if (startMockInterviewBtn) {
            startMockInterviewBtn.addEventListener('click', async () => {
                if (isResumeUploading) return;
                setResumeStatus('', null);
                const file = stagedResumeFile || selectedResumeFile || (resumeInput && resumeInput.files && resumeInput.files[0]) || null;
                if (!file) {
                    resetResumeResults();
                    stagedResumeFile = null;
                    lastExtractedFile = null;
                    selectedTargetRole = '';
                    setResumeStatus('Please select and upload a resume first.', 'error');
                    return;
                }
                const validationError = validateResumeFile(file);
                if (validationError) {
                    resetResumeResults();
                    stagedResumeFile = null;
                    lastExtractedFile = null;
                    selectedTargetRole = '';
                    setResumeStatus(validationError, 'error');
                    return;
                }
                const nextTargetRole = targetRoleInput && typeof targetRoleInput.value === 'string'
                    ? targetRoleInput.value.replace(/[\x00-\x1f\x7f]+/g, ' ').trim().replace(/\s+/g, ' ').slice(0, 120).trim()
                    : '';
                if (file === lastExtractedFile && nextTargetRole === selectedTargetRole) {
                    setResumeStatus('Resume already analyzed. Select a different resume or update the target role to re-analyze.', 'success');
                    return;
                }
                resetResumeResults();
                stagedResumeFile = file;
                lastExtractedFile = null;
                selectedTargetRole = '';
                if (resumeFilenameEl) resumeFilenameEl.textContent = file.name;
                stopMockInterviewSpeech();
                isResumeUploading = true;
                startMockInterviewBtn.disabled = true;
                startMockInterviewBtn.classList.add('is-loading');
                startMockInterviewBtn.textContent = 'Analyzing...';
                setResumeStatus('Analyzing resume...', null);
                try {
                    const cacheApi = window.ResumeCache;
                    const fileHash = cacheApi && typeof cacheApi.hashFile === 'function'
                        ? await cacheApi.hashFile(file)
                        : null;
                    const cachedData = fileHash && cacheApi && typeof cacheApi.getCachedExtraction === 'function'
                        ? await cacheApi.getCachedExtraction({
                            userId: currentUserId,
                            fileHash,
                            targetRole: nextTargetRole
                        })
                        : null;

                    if (cachedData && typeof cachedData === 'object' && typeof cachedData.status === 'string') {
                        const cachedStatus = cachedData.status.trim().toLowerCase();
                        lastExtractedFile = file;
                        selectedTargetRole = nextTargetRole;
                        if (cachedStatus === 'needs_review') {
                            setResumeStatus('Resume analyzed (needs review).', 'success');
                        } else {
                            setResumeStatus('Resume analyzed successfully.', 'success');
                        }
                        renderResumeAnalysis(cachedData);
                        if (cachedStatus !== 'invalid') {
                            speakInterviewQuestionsWithOrb(cachedData.interview_questions);
                        }
                        return;
                    }

                    const form = new FormData();
                    form.append('file', file);
                    if (nextTargetRole) {
                        form.append('target_role', nextTargetRole);
                    }
                    const res = await fetch('/interview/upload-resume', {
                        method: 'POST',
                        body: form
                    });
                    let data = null;
                    try { data = await res.json(); } catch (_) {}
                    if (!res.ok) {
                        const errMsg = (data && data.detail) ? data.detail : `Error ${res.status}`;
                        setResumeStatus(`Upload failed: ${errMsg}`, 'error');
                    } else if (!data || typeof data !== 'object' || typeof data.status !== 'string') {
                        setResumeStatus('Invalid response from resume analysis service.', 'error');
                    } else {
                        const statusVal = data.status.trim().toLowerCase();
                        if (statusVal === 'invalid') {
                            setResumeStatus('Resume validation failed: uploaded document is not a valid resume.', 'error');
                        } else if (statusVal === 'needs_review') {
                            lastExtractedFile = file;
                            selectedTargetRole = nextTargetRole;
                            setResumeStatus('Resume analyzed (needs review).', 'success');
                        } else {
                            lastExtractedFile = file;
                            selectedTargetRole = nextTargetRole;
                            setResumeStatus('Resume analyzed successfully.', 'success');
                        }

                        if (fileHash && statusVal !== 'invalid' && cacheApi && typeof cacheApi.setCachedExtraction === 'function') {
                            await cacheApi.setCachedExtraction({
                                userId: currentUserId,
                                fileHash,
                                targetRole: nextTargetRole,
                                response: data
                            });
                        }

                        renderResumeAnalysis(data);
                        if (statusVal !== 'invalid') {
                            speakInterviewQuestionsWithOrb(data.interview_questions);
                        }
                    }
                } catch (e) {
                    setResumeStatus(`Network error: ${e && e.message ? e.message : e}`, 'error');
                } finally {
                    isResumeUploading = false;
                    startMockInterviewBtn.disabled = false;
                    startMockInterviewBtn.classList.remove('is-loading');
                    startMockInterviewBtn.textContent = 'Start Mock Interview';
                }
            });
        }

    });

        /* ===== GOOGLE & CANDIDATE AUTHENTICATION ===== */
        async function initializeAuth() {
            try {
                const res = await fetch('/auth/config');
                if (res.ok) {
                    const data = await res.json();
                    googleClientId = data.google_client_id || "";

                    if (googleClientId) waitForGoogleIdentity();
                }
            } catch (err) {
                console.warn('Auth config init note:', err);
            }

            // Restore stored user profile visual state if present
            const storedName = localStorage.getItem('career_bot_user_name');
            const storedEmail = localStorage.getItem('career_bot_user_email');
            const storedPic = localStorage.getItem('career_bot_user_pic');

            if (currentUserId && (storedName || storedEmail)) {
                renderUserAccountBadge({
                    id: currentUserId,
                    name: storedName || 'Candidate',
                    email: storedEmail || '',
                    picture_url: storedPic || ''
                });
            }
        }

        function _restoreAdvisorContextFromCache() {
            const name   = localStorage.getItem('career_bot_user_name');
            const email  = localStorage.getItem('career_bot_user_email');
            const role   = localStorage.getItem('career_bot_user_role');
            const exp    = localStorage.getItem('career_bot_user_exp');
            const skills = localStorage.getItem('career_bot_user_skills');
            const ctxName = document.getElementById('ctx_user_name');
            if (ctxName && (name || email)) ctxName.textContent = name || email;
            const ctxRole = document.getElementById('ctx_target_domain');
            if (ctxRole && role) ctxRole.textContent = role;
            const ctxExp = document.getElementById('ctx_experience');
            if (ctxExp && exp) ctxExp.textContent = exp + ' years';
            const ctxSkills = document.getElementById('ctx_skills');
            if (ctxSkills && skills) ctxSkills.textContent = skills;
        }

        function waitForGoogleIdentity(attempts = 20) {
            if (googleClientId && window.google && google.accounts && google.accounts.id) {
                setupGoogleIdentity(googleClientId);
            } else if (attempts > 0) {
                window.setTimeout(() => waitForGoogleIdentity(attempts - 1), 250);
            }
        }
        function setupGoogleIdentity(clientId) {
            googleClientId = clientId;
            if (!window.google || !google.accounts || !google.accounts.id) return;
            try {
                if (!googleIdentityInitialized) {
                    google.accounts.id.initialize({ client_id: googleClientId, callback: handleGoogleCredentialResponse, auto_select: false });
                    googleIdentityInitialized = true;
                }
                renderGoogleLoginButton();
            } catch (e) { console.warn('Google setup error:', e); }
        }

        function renderGoogleLoginButton() {
            if (_googleButtonRendered) return;
            const slot = document.getElementById('modal_google_btn_slot');
            if (!slot || !googleIdentityInitialized) return;
            slot.innerHTML = '';
            google.accounts.id.renderButton(slot, {
                theme: 'outline',
                size: 'large',
                text: 'continue_with',
                shape: 'pill',
                width: Math.max(180, Math.min(250, Math.floor(slot.getBoundingClientRect().width)))
            });
            _googleButtonRendered = true;
        }

        function requireAuthentication(continuation) {
            if (currentUserId) return true;
            pendingAuthAction = continuation;
            openAuthModal();
            return false;
        }

        function runPendingAuthAction() {
            const continuation = pendingAuthAction;
            pendingAuthAction = null;
            if (typeof continuation === 'function') window.setTimeout(continuation, 0);
        }

        async function handleGoogleCredentialResponse(response) {
            if (!response || !response.credential) return;

            const btnSlot = document.getElementById('modal_google_btn_slot');
            const prevSlotHtml = btnSlot ? btnSlot.innerHTML : '';
            if (btnSlot) {
                btnSlot.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;gap:10px;padding:10px 0;color:#cbd5e1;font-size:0.9rem;"><span style="width:16px;height:16px;border:2px solid rgba(96,165,250,0.3);border-top-color:#3b82f6;border-radius:50%;display:inline-block;animation:spin 0.8s linear infinite;"></span><span>Signing you in…</span></div>';
            }

            try {
                let clientDecoded = {};
                try {
                    const base64Url = response.credential.split('.')[1];
                    const base64 = base64Url.replace(/-/g, '+').replace(/_/g, '/');
                    clientDecoded = JSON.parse(decodeURIComponent(atob(base64).split('').map(c => {
                        return '%' + ('00' + c.charCodeAt(0).toString(16)).slice(-2);
                    }).join('')));
                } catch (e) {
                    console.warn('Local JWT parse note:', e);
                }

                const res = await fetch('/auth/google', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        credential: response.credential,
                        email: clientDecoded.email || null,
                        name: clientDecoded.name || null,
                        google_id: clientDecoded.sub || null,
                        picture: clientDecoded.picture || null
                    })
                });

                if (!res.ok) {
                    // Surface the server's safe, actionable reason rather than masking it
                    // behind a generic browser message.
                    const errorBody = await res.json().catch(() => ({}));
                    throw new Error(errorBody.detail || `Google sign-in failed (HTTP ${res.status}).`);
                }

                const user = await res.json();
                onUserAuthenticated(user, true);
                closeAuthModal();
            } catch (err) {
                if (btnSlot) btnSlot.innerHTML = prevSlotHtml;
                console.error('Google Sign-in error:', err);
                alert('Authentication failed: ' + err.message);
            }
        }

        function resetMockInterviewState() {
            stopMockInterviewSpeech();
            renderedQuestionCards = [];
            const panel = document.getElementById('resume_analysis_panel');
            if (panel) panel.hidden = true;
            const statusEl = document.getElementById('resume_status');
            if (statusEl) {
                statusEl.textContent = '';
                statusEl.className = 'resume-status';
            }
            const qListEl = document.getElementById('resume_interview_questions_list');
            if (qListEl) {
                qListEl.textContent = '';
                qListEl.hidden = true;
            }
            const qEmptyEl = document.getElementById('resume_interview_questions_empty');
            if (qEmptyEl) qEmptyEl.hidden = true;
            const startControls = document.getElementById('mock_interview_start_controls');
            if (startControls) startControls.hidden = true;
            const resumeInputEl = document.getElementById('resume_file_input');
            if (resumeInputEl) resumeInputEl.value = '';
            const filenameEl = document.getElementById('resume_filename');
            if (filenameEl) filenameEl.textContent = 'No file selected';
            window.dispatchEvent(new CustomEvent('hkd:resume-state-reset'));
        }

        function onUserAuthenticated(user, checkFirstTime = false) {
            const previousUserId = currentUserId;
            currentUserId = user.id;
            currentUserData = user;
            if (previousUserId !== user.id) {
                resetMockInterviewState();
                if (previousUserId && window.ResumeCache && typeof window.ResumeCache.clearUserCache === 'function') {
                    window.ResumeCache.clearUserCache(previousUserId);
                }
            }

            localStorage.setItem('career_bot_user_id', user.id);
            if (user.access_token) {
                currentUserToken = user.access_token;
                localStorage.setItem('career_bot_token', user.access_token);
            }
            if (user.name) localStorage.setItem('career_bot_user_name', user.name);
            if (user.email) localStorage.setItem('career_bot_user_email', user.email);
            if (user.picture_url) localStorage.setItem('career_bot_user_pic', user.picture_url);
            if (user.current_role) localStorage.setItem('career_bot_user_role', user.current_role);
            if (user.years_of_experience) localStorage.setItem('career_bot_user_exp', user.years_of_experience);
            if (user.skills) localStorage.setItem('career_bot_user_skills', user.skills);

            renderUserAccountBadge(user);
            refreshRaceResultCard();
            populateProfileForm(user);
            loadSessions();

            // Reveal the sidebar profile card
            const sidebarBadge = document.getElementById('sidebar_profile_badge');
            if (sidebarBadge) {
                sidebarBadge.style.display = 'block';
                document.getElementById('sidebar_profile_name').textContent = user.name || user.email || 'Candidate';
            }

            if (pendingAuthAction) {
                trackRaceEvent('signin_completed');
                runPendingAuthAction();
            } else if (checkFirstTime && (!user.education || !user.skills)) {
                openProfileModal();
            }
        }

        function renderUserAccountBadge(user) {
            const loginTrigger = document.getElementById('btn_login_trigger');
           if (loginTrigger) loginTrigger.style.display = 'none';
            const googleBtn = document.getElementById('google_btn_container');
            if (googleBtn) googleBtn.style.display = 'none';

            const badge = document.getElementById('user_account_badge');
            if (badge) badge.style.display = 'inline-flex';

            const userDisplayName = document.getElementById('user_display_name');
            if (userDisplayName) userDisplayName.textContent = user.name || 'Candidate';
            const userDisplayEmail = document.getElementById('user_display_email');
            if (userDisplayEmail) userDisplayEmail.textContent = user.email || 'Verified Profile';

            const avatarImg = document.getElementById('user_avatar_img');
            const avatarInitials = document.getElementById('user_avatar_initials');

            const nameParts = (user.name || '').trim().split(/\s+/).filter(Boolean);
            let initials = 'U';
            if (nameParts.length >= 2) {
                initials = (nameParts[0][0] + nameParts[nameParts.length - 1][0]).toUpperCase();
            } else if (nameParts.length === 1) {
                initials = nameParts[0].slice(0, 2).toUpperCase();
            } else if (user.email) {
                initials = user.email.slice(0, 2).toUpperCase();
            }

            if (avatarImg && avatarInitials) {
                if (user.picture_url) {
                    avatarImg.src = user.picture_url;
                    avatarImg.style.display = 'block';
                    avatarInitials.style.display = 'none';
                } else {
                    avatarImg.style.display = 'none';
                    avatarInitials.style.display = 'flex';
                    avatarInitials.textContent = initials;
                }
            }

            const sidebarBadge = document.getElementById('sidebar_profile_badge');
            if (sidebarBadge) {
                sidebarBadge.style.display = 'flex';
                const sidebarName = document.getElementById('sidebar_profile_name');
                if (sidebarName) sidebarName.textContent = user.name || user.email || 'Candidate';
                const syncedLabel = document.getElementById('sidebar_synced_label');
                if (syncedLabel) syncedLabel.hidden = false;
                const sidebarInitials = document.getElementById('sidebar_user_initials');
                if (sidebarInitials) sidebarInitials.textContent = initials;
            }

            // Sync Advisor Context right panel
            const ctxName = document.getElementById('ctx_user_name');
            if (ctxName) ctxName.textContent = user.name || user.email || '[Not set]';
            if (user.current_role) {
                const ctxRole = document.getElementById('ctx_target_domain');
                if (ctxRole) ctxRole.textContent = user.current_role;
            }
            if (user.years_of_experience) {
                const ctxExp = document.getElementById('ctx_experience');
                if (ctxExp) ctxExp.textContent = user.years_of_experience;
            }
            if (user.skills) {
                const ctxSkills = document.getElementById('ctx_skills');
                if (ctxSkills) ctxSkills.textContent = user.skills;
            }
        }

        function signOutUser() {
            const previousUserId = currentUserId;
            currentUserId = null;
            currentUserToken = null;
            currentUserData = null;
            resetMockInterviewState();
            if (window.ResumeCache && typeof window.ResumeCache.clearUserCache === 'function') {
                window.ResumeCache.clearUserCache(previousUserId || 'anonymous');
            }
            localStorage.removeItem('career_bot_user_id');
            localStorage.removeItem('career_bot_token');
            localStorage.removeItem('career_bot_user_name');
            localStorage.removeItem('career_bot_user_email');
            localStorage.removeItem('career_bot_user_pic');
            localStorage.removeItem('career_bot_session_id');
            sessionStorage.removeItem('hkd_pending_prompt');

            const sidebarName = document.getElementById('sidebar_profile_name');
            if (sidebarName) sidebarName.textContent = 'Guest';
            const sidebarInitials = document.getElementById('sidebar_user_initials');
            if (sidebarInitials) sidebarInitials.textContent = '';
            const syncedLabel = document.getElementById('sidebar_synced_label');
            if (syncedLabel) syncedLabel.hidden = true;

            const ctxName = document.getElementById('ctx_user_name');
            if (ctxName) ctxName.textContent = '[Not set]';
            const ctxRole = document.getElementById('ctx_target_domain');
            if (ctxRole) ctxRole.textContent = '[Not set]';
            const ctxExp = document.getElementById('ctx_experience');
            if (ctxExp) ctxExp.textContent = '[Not set]';
            const ctxSkills = document.getElementById('ctx_skills');
            if (ctxSkills) ctxSkills.textContent = '[Not set]';

            // Restore the branded login entry point.
            const loginTrigger = document.getElementById('btn_login_trigger');
            if (loginTrigger) loginTrigger.style.display = 'inline-flex';

            const accountBadge = document.getElementById('user_account_badge');
            if (accountBadge) accountBadge.style.display = 'none';

            // Clear inputs
            ['prof_name', 'prof_email', 'prof_education', 'prof_role', 'prof_experience', 'prof_skills'].forEach(id => {
                const el = document.getElementById(id);
                if (el) el.value = '';
            });

            startNewSession();
        }

        let _lastModalFocus = null;
        function loadGoogleIdentityScript() {
            if (window.google?.accounts?.id || document.getElementById('gsi_client_script')) return;
            const s = document.createElement('script');
            s.id = 'gsi_client_script';
            s.src = 'https://accounts.google.com/gsi/client';
            s.async = true;
            s.defer = true;
            s.onload = () => { if (googleClientId) waitForGoogleIdentity(); };
            s.onerror = () => {
                const slot = document.getElementById('modal_google_btn_slot');
                if (slot) slot.textContent = "Sign-in couldn't load. Disable your ad blocker or try again.";
            };
            document.head.appendChild(s);
        }
        document.addEventListener('DOMContentLoaded', () => {
            const loginBtn = document.getElementById('btn_login_trigger');
            if (loginBtn) {
                loginBtn.addEventListener('pointerenter', loadGoogleIdentityScript, { once: true });
                loginBtn.addEventListener('focus', loadGoogleIdentityScript, { once: true });
            }
        });

        function openAuthModal() {
            _lastModalFocus = document.activeElement;
            const overlay = document.getElementById('auth_modal_overlay');
            if (overlay) overlay.classList.add('open');
            trackRaceEvent('signin_shown');
            loadGoogleIdentityScript();
            if (googleClientId) waitForGoogleIdentity();
        }

        function closeAuthModal() {
            const overlay = document.getElementById('auth_modal_overlay');
            if (overlay) overlay.classList.remove('open');
            if (_lastModalFocus && typeof _lastModalFocus.focus === 'function') _lastModalFocus.focus();
            _lastModalFocus = null;
        }

        /* ===== PROFILE MODAL ===== */
        function openProfileModal() {
            if (!requireAuthentication(openProfileModal)) return;
            _lastModalFocus = document.activeElement;
            trackRaceEvent('profile_started');
            const overlay = document.getElementById('profile_modal_overlay');
            if (overlay) overlay.classList.add('open');
            if (currentUserId) {
                loadUserProfile();
            }
        }

        function closeProfileModal() {
            document.getElementById('profile_modal_overlay').classList.remove('open');
        }

        async function saveCandidateProfile() {
            if (!currentUserId) return;
            const payload = {
                name: document.getElementById('prof_name').value.trim(),
                education: document.getElementById('prof_education').value.trim(),
                current_role: document.getElementById('prof_role').value.trim(),
                years_of_experience: document.getElementById('prof_experience').value.trim(),
                skills: document.getElementById('prof_skills').value.trim()
            };

            try {
                const res = await fetch(`/profile/${currentUserId}`, {
                    method: 'PUT',
                    headers: getAuthHeaders(),
                    body: JSON.stringify(payload)
                });

                if (res.ok) {
                    const data = await res.json();
                    if (data.name) localStorage.setItem('career_bot_user_name', data.name);
                    if (data.email) localStorage.setItem('career_bot_user_email', data.email);
                    if (data.current_role) localStorage.setItem('career_bot_user_role', data.current_role);
                    if (data.years_of_experience) localStorage.setItem('career_bot_user_exp', data.years_of_experience);
                    if (data.skills) localStorage.setItem('career_bot_user_skills', data.skills);
                    renderUserAccountBadge(data);
                    populateProfileForm(data);
                    closeProfileModal();
                    if (typeof showToast === 'function') showToast('Profile and skills updated successfully!', 'success');
                }
            } catch (err) {
                console.error('Error saving profile:', err);
            }
        }

        async function loadUserProfile() {
            try {
                const res = await fetch(`/profile/${currentUserId}`, {
                    headers: getAuthHeaders()
                });
                if (res.ok) {
                    const p = await res.json();
                    populateProfileForm(p);
                }
            } catch (err) {
                console.error('Error loading profile:', err);
            }
        }

        function populateProfileForm(p) {
            if (!p) return;
            const fieldMap = {
                prof_name: p.name || '',
                prof_email: p.email || '',
                prof_education: p.education || '',
                prof_role: p.current_role || '',
                prof_experience: p.years_of_experience || '',
                prof_skills: p.skills || ''
            };
            Object.entries(fieldMap).forEach(([id, val]) => {
                const el = document.getElementById(id);
                if (el) el.value = val;
            });

            const sidebarName = document.getElementById('sidebar_profile_name');
            if (sidebarName) sidebarName.textContent = p.name || p.email || 'Candidate';

            const nameParts = (p.name || '').trim().split(/\s+/).filter(Boolean);
            let initials = 'U';
            if (nameParts.length >= 2) {
                initials = (nameParts[0][0] + nameParts[nameParts.length - 1][0]).toUpperCase();
            } else if (nameParts.length === 1) {
                initials = nameParts[0].slice(0, 2).toUpperCase();
            } else if (p.email) {
                initials = p.email.slice(0, 2).toUpperCase();
            }
            const sidebarInitials = document.getElementById('sidebar_user_initials');
            if (sidebarInitials) sidebarInitials.textContent = initials;

            const ctxName = document.getElementById('ctx_user_name');
            if (ctxName) ctxName.textContent = p.name || p.email || '[Not set]';
            const ctxRole = document.getElementById('ctx_target_domain');
            if (ctxRole) ctxRole.textContent = p.current_role || '[Not set]';
            const ctxExp = document.getElementById('ctx_experience');
            if (ctxExp) ctxExp.textContent = p.years_of_experience || '[Not set]';
            const ctxSkills = document.getElementById('ctx_skills');
            if (ctxSkills) ctxSkills.textContent = p.skills || '[Not set]';
        }

        /* ===== SESSIONS ===== */
        async function loadSessions() {
            if (!currentUserId) return;
            try {
                const res = await fetch('/sessions', {
                    headers: getAuthHeaders()
                });
                if (!res.ok) return;
                const sessions = await res.json();
                const container = document.getElementById('session_list_container');

                if (!sessions.length) {
                    container.innerHTML = '<div class="session-empty-text">Your past consultations will appear here.</div>';
                    return;
                }

                container.innerHTML = sessions.map(s => `
                    <div class="session-card ${s.id === currentSessionId ? 'active' : ''}"
                         onclick="selectSession('${s.id}')"
                         title="${escapeHtml(s.title || 'Consultation')}">
                        ${escapeHtml(s.title || 'Consultation')}
                    </div>
                `).join('');
            } catch (err) {
                console.error('Error loading sessions:', err);
            }
        }

        async function selectSession(sessionId) {
            currentSessionId = sessionId;
            localStorage.setItem('career_bot_session_id', sessionId);
            await loadSessionMessages(sessionId);
            await loadSessions();
        }

        function startNewSession() {
            currentSessionId = null;
            localStorage.removeItem('career_bot_session_id');
            sessionStorage.removeItem('hkd_pending_prompt');
            // Reset job pagination counters so new session gets a fresh 4+2+2 quota
            _jobPageState.allJobs = [];
            _jobPageState.visibleCount = 0;
            _jobPageState.sessionTotal = 0;
            const stream = document.getElementById('messages_stream');
            if (stream) {
                stream.innerHTML = '';
            }
            if (typeof updateConversationVisibility === 'function') {
                updateConversationVisibility();
            }
            loadSessions();
        }

        async function loadSessionMessages(sessionId) {
            try {
                const res = await fetch(`/sessions/${sessionId}/messages`, {
                    headers: getAuthHeaders()
                });
                if (!res.ok) return;
                const messages = await res.json();
                if (!messages.length) { startNewSession(); return; }

                const stream = document.getElementById('messages_stream');
                stream.innerHTML = '';

                _jobPageState.sessionTotal = 0;
                messages.forEach(m => {
                    if (m.role === 'user') {
                        renderUserMessage(m.content);
                    } else {
                        renderAssistantMessage(m.content, {
                            interests: m.extracted_interests,
                            career_category: m.career_category,
                            explanation: m.explanation,
                            job_titles: m.job_titles,
                            open_jobs: m.open_jobs
                        }, true);
                    }
                });
                scrollStreamToBottom();
            } catch (err) {
                console.error('Error loading session messages:', err);
            }
        }






        function trackRaceEvent(eventName, params = {}) {
            try {
                if (typeof window.gtag === 'function') {
                    window.gtag('event', eventName, {
                        from_leaderboard: sessionStorage.getItem('hkd_lb_ref') === '1',
                        ...params
                    });
                }
            } catch {}
        }

        if (window.location.search.includes('from=leaderboard')) {
            sessionStorage.setItem('hkd_lb_ref', '1');
        }
        if (document.getElementById('ai_race')) {
            trackRaceEvent('daily_contest_page_viewed');
        }

        function refreshRaceResultCard() {
            const date = document.getElementById('race_result_date');
            if (!date) return;
            const formattedDate = new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', year: 'numeric' }).format(new Date());
            date.textContent = `Contest date: ${formattedDate}`;
            const heroDate = document.getElementById('race_contest_date');
            if (heroDate) heroDate.textContent = formattedDate;
        }

        let raceQuestions = [], raceTimer = null, raceSubmissionQueue = Promise.resolve(), raceAnsweredMap = {}, raceFinished = false;
        const raceHeaders = () => ({ 'Content-Type': 'application/json', 'Authorization': `Bearer ${currentUserToken || ''}` });
        const simulatedLeaderboard = [
            ['Aarav Sharma', 14], ['Priya Nair', 13], ['Rohan Mehta', 12], ['Ananya Iyer', 12], ['Kavya Singh', 11], ['Vikram Rao', 10]
        ];
        function renderMovingLeaderboard() {
            const rows = document.getElementById('moving_leaderboard_rows');
            if (!rows) return;
            rows.innerHTML = simulatedLeaderboard.slice(0, 6).map(([name, score], index) => `<div class="moving-leaderboard-row" style="animation-delay:${index * 55}ms"><b>#${index + 1}</b><span>${name}</span><em>${score}/15</em></div>`).join('');
        }
        renderMovingLeaderboard();
        function enterContestWithWhoosh(btn) {
            if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
                openRaceModal();
                return;
            }
            const corners = ['tl', 'tr', 'bl', 'br'].map((pos) => {
                const el = document.createElement('div');
                el.className = `contest-whoosh-corner contest-whoosh-${pos}`;
                document.body.appendChild(el);
                return el;
            });
            setTimeout(() => {
                corners.forEach((el) => el.remove());
                openRaceModal();
            }, 320);
        }
        async function loadRaceStatus() {
            if (!currentUserToken) return;
            try {
                const r = await fetch('/race/today', {headers: raceHeaders()});
                const data = await r.json();
                if (!r.ok) return;
                window._raceLastTopic = data.theme || 'Daily Contest';
                const label = document.getElementById('race_seat_status');
                if (label) label.textContent = `Topic: ${data.theme || "Today's Challenge"}`;
                const inlineTopic = document.getElementById('race_modal_topic_inline');
                if (inlineTopic) inlineTopic.textContent = data.theme || 'Technical Challenge';
                const topicName = document.getElementById('race_modal_topic_name');
                if (topicName) topicName.textContent = data.theme || 'Core Engineering';
                if (data.attempt_status === 'completed') {
                    const intro = document.getElementById('race_intro');
                    const play = document.getElementById('race_play');
                    const complete = document.getElementById('race_complete');
                    const completeText = document.getElementById('race_complete_text');
                    const startBtn = document.getElementById('race_start_btn');
                    const entryBtn = document.getElementById('race_entry_btn');
                    const entryLabel = document.getElementById('race_entry_btn_label');
                    const standingsBtn = document.querySelector('.btn-race-standings');
                    if (entryLabel) entryLabel.textContent = "View today's leaderboard";
                    if (entryBtn) {
                        entryBtn.classList.remove('cta-shimmer');
                        entryBtn.onclick = () => {
                            trackRaceEvent('leaderboard_cta_clicked', { completed: true });
                            window.open('/race/leaderboard/page', '_blank', 'noopener,noreferrer');
                        };
                    }
                    if (standingsBtn) {
                        standingsBtn.hidden = false;
                        standingsBtn.href = '#';
                        standingsBtn.removeAttribute('target');
                        standingsBtn.removeAttribute('rel');
                        standingsBtn.setAttribute('aria-label', 'Challenge a Friend');
                        standingsBtn.onclick = (e) => {
                            e.preventDefault();
                            trackRaceEvent('challenge_friend_clicked', { completed: true });
                            shareRaceResult();
                        };
                        const span = standingsBtn.querySelector('span');
                        if (span) span.textContent = 'Challenge a Friend';
                    }
                    if (intro) intro.hidden = true;
                    if (play) play.hidden = true;
                    if (complete) complete.hidden = false;
                    if (completeText) completeText.innerHTML = "You've already completed today's contest.<br>View your rank or come back tomorrow for the next contest!";
                    if (startBtn) { startBtn.disabled = true; startBtn.textContent = "Contest Completed Today"; }
                }
            } catch (e) { console.error('Unable to load race status', e); }
        }
        async function showRaceLeaderboard() {
            const overlay = document.getElementById('race_leaderboard_overlay');
            const rows = document.getElementById('race_leaderboard_rows');
            const date = document.getElementById('race_leaderboard_date');
            overlay.classList.add('open');
            rows.innerHTML = '<p class="race-status">Loading live standings…</p>';
            try {
                const response = await fetch('/race/leaderboard');
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'Unable to load the leaderboard.');
                date.textContent = `Contest date: ${data.contest_date}`;
                const entries = data.entries || [];
                rows.innerHTML = entries.length ? entries.map(entry => `<article class="leaderboard-row ${entry.rank === 1 ? 'leaderboard-row-winner' : ''}"><strong>#${entry.rank}</strong><span>${escapeHtml(entry.display_name)}</span><b>${entry.score}/15</b><time>${(entry.total_time_ms / 1000).toFixed(1)}s</time></article>`).join('') : '<p class="race-status">No completed attempts yet today.</p>';
            } catch (error) { rows.innerHTML = `<p class="race-status">${escapeHtml(error.message)}</p>`; }
        }
        function closeRaceLeaderboard() { document.getElementById('race_leaderboard_overlay').classList.remove('open'); }
        async function finishRace(data) {
            if (raceFinished) return;
            raceFinished = true;
            clearInterval(raceTimer);
            trackRaceEvent('contest_submitted');
            const play = document.getElementById('race_play');
            const complete = document.getElementById('race_complete');
            const completeText = document.getElementById('race_complete_text');
            const status = document.getElementById('race_payment_status');
            if (status) status.textContent = '';
            if (play) play.hidden = true;
            if (complete) complete.hidden = false;
            const score = (data && typeof data.score === 'number') ? data.score : null;
            if (score !== null) window._raceLastScore = score;
            if (data && data.rank != null && score !== null) {
                const secs = Math.round((data.total_time_ms || 0) / 1000);
                window._raceLastTime = secs;
                if (completeText) {
                    completeText.textContent = `🏆 Rank #${data.rank} — ${score}/15 in ${secs}s.`;
                }
                trackRaceEvent('rank_revealed', { rank: data.rank, score });
                loadRaceStatus();
                return;
            }
            if (completeText) {
                completeText.textContent = score !== null
                    ? `Final score: ${score}/15 — Calculating your leaderboard rank…`
                    : 'Contest submitted — Calculating your leaderboard rank…';
            }
            if (typeof refreshRaceResultCard === 'function') refreshRaceResultCard();
            try {
                const r = await fetch('/race/leaderboard/7days', { headers: raceHeaders() });
                if (r.ok) {
                    const lb = await r.json();
                    const mine = lb.my_today;
                    if (mine && mine.attempted && completeText) {
                        const secs = Math.round((mine.total_time_ms || 0) / 1000);
                        window._raceLastScore = mine.score;
                        window._raceLastTime = secs;
                        window._raceLastTopic = mine.theme || window._raceLastTopic || 'Daily Contest';
                        completeText.textContent = mine.rank
                            ? `🏆 Rank #${mine.rank} — ${mine.score}/15 in ${secs}s.`
                            : `Saved: ${mine.score}/15 in ${secs}s. Ranking update is pending — check the leaderboard shortly.`;
                        trackRaceEvent('rank_revealed', { rank: mine.rank, score: mine.score });
                    }
                }
            } catch {}
            loadRaceStatus();
        }

        function shareRaceResult() {
            const score = typeof window._raceLastScore === 'number' ? window._raceLastScore : '?';
            const time = typeof window._raceLastTime === 'number' ? ` in ${window._raceLastTime}s` : '';
            const topic = window._raceLastTopic || 'Daily Contest';
            const url = 'https://hirekrkedekho.in/#ai_race';
            const text = `🏆 I scored ${score}/15${time} in HireKrkeDekho's ${topic} contest. Can you beat me?`;
            if (navigator.share) {
                navigator.share({ title: 'HireKrkeDekho Daily Contest', text, url }).catch(() => {});
                return;
            }
            window.open(`https://wa.me/?text=${encodeURIComponent(`${text}\n${url}`)}`, '_blank');
        }
async function startRaceAttempt() {
    const status = document.getElementById('race_payment_status');
    const startBtn = document.getElementById('race_start_btn');
    if (startBtn && startBtn.disabled) return;
    if (startBtn) startBtn.disabled = true;

    status.textContent = "Loading today's questions…";

    try {
        const r = await fetch('/race/start', {
            method: 'POST',
            headers: raceHeaders()
        });
        const data = await r.json();

        if (r.status === 401) {
            localStorage.removeItem('career_bot_token');
            currentUserToken = null;
            if (startBtn) startBtn.disabled = false;
            status.textContent = "Session expired. Please sign in with Google to continue.";
            requireAuthentication(startRaceAttempt);
            return;
        }

        if (r.status === 409) {
            if (startBtn) {
                startBtn.disabled = true;
                startBtn.textContent = 'Already completed today!';
            }
            status.textContent = data.detail || "You have already completed today's contest. Come back tomorrow!";
            return;
        }

        if (!r.ok) throw new Error(data.detail || 'Unable to start the contest.');

        if (data.theme) {
            window._raceLastTopic = data.theme;

            const inlineTopic = document.getElementById('race_modal_topic_inline');
            if (inlineTopic) inlineTopic.textContent = data.theme;

            const topicName = document.getElementById('race_modal_topic_name');
            if (topicName) topicName.textContent = data.theme;
        }

        trackRaceEvent('contest_started');
        raceQuestions = data.questions;
        document.getElementById('race_intro').hidden = true;
        document.getElementById('race_play').hidden = false;
        status.textContent = '';

        raceSubmissionQueue = Promise.resolve();
        raceAnsweredMap = {};
        raceFinished = false;
        renderRaceQuestion(data.current_question || 0);

    } catch (e) {
        if (startBtn) startBtn.disabled = false;
        status.textContent = e.message;
    }
}


        function renderRaceQuestion(index) {
            const q = raceQuestions[index];
            if (!q) return;
            const play = document.getElementById('race_play');
            play.classList.remove('race-question-leaving');
            play.classList.add('race-question-entering');
            document.getElementById('race_question_count').textContent = `Question ${index + 1} of ${raceQuestions.length}`;
            document.getElementById('race_question_text').textContent = q.question;
            const options = document.getElementById('race_options');
            
            // If question or options are long, or on wider screens, use 2-column x 2-row layout to fit in single viewport frame
            const isLongQuestion = (q.question && q.question.length > 90);
            const totalOptChars = (q.options || []).reduce((acc, opt) => acc + (opt ? opt.length : 0), 0);
            const isLongOptionText = totalOptChars > 120 || (q.options || []).some(opt => opt && opt.length > 45);
            
            if (options) {
                if (isLongQuestion || isLongOptionText) {
                    options.classList.add('race-options-2col');
                } else {
                    options.classList.remove('race-options-2col');
                }
                options.innerHTML = q.options.map((o, i) => `<button type="button" onclick="submitRaceAnswer(${index}, ${i})"><span class="opt-key">${String.fromCharCode(65 + i)}</span><span class="opt-text">${escapeHtml(o)}</span></button>`).join('');
            }
            requestAnimationFrame(() => play.classList.remove('race-question-entering'));
            let remaining = 17;
            clearInterval(raceTimer);
            const timer = document.getElementById('race_timer');
            const bar = document.getElementById('race_timer_bar');
            timer.textContent = remaining;
            bar.style.width = '100%';
            raceTimer = setInterval(() => {
                remaining--;
                timer.textContent = Math.max(0, remaining);
                bar.style.width = `${Math.max(0, remaining) / 17 * 100}%`;
                if (remaining <= 0) {
                    clearInterval(raceTimer);
                    submitRaceAnswer(index, -1);
                }
            }, 1000);
        }

        function submitRaceAnswer(questionIndex, optionIndex) {
            if (raceAnsweredMap[questionIndex] !== undefined) return;
            raceAnsweredMap[questionIndex] = optionIndex;
            clearInterval(raceTimer);

            const options = document.getElementById('race_options');
            const selected = optionIndex >= 0 && options ? options.children[optionIndex] : null;
            if (selected) selected.classList.add('race-option-selected');
            if (options) options.querySelectorAll('button').forEach(b => b.disabled = true);

            const isLast = (questionIndex >= 14 || questionIndex >= raceQuestions.length - 1);
            if (!isLast) {
                const nextPlay = document.getElementById('race_play');
                if (nextPlay) nextPlay.classList.add('race-question-leaving');
                window.setTimeout(() => renderRaceQuestion(questionIndex + 1), 120);
            } else {
                const status = document.getElementById('race_payment_status');
                const play = document.getElementById('race_play');
                const complete = document.getElementById('race_complete');
                const completeText = document.getElementById('race_complete_text');

                if (play) play.hidden = true;
                if (complete) complete.hidden = false;

                if (completeText) {
                    completeText.innerHTML =
                        '<span class="race-score-loader" aria-hidden="true"></span> Calculating your final score…';
                }

                if (status) status.textContent = '';
            }
            raceSubmissionQueue = raceSubmissionQueue.catch(() => {}).then(async () => {
                if (raceFinished && !isLast) return;
                let attempts = 0;
                while (attempts < 3) {
                    try {
                        const r = await fetch('/race/answer', {
                            method: 'POST',
                            headers: raceHeaders(),
                            body: JSON.stringify({ question_index: questionIndex, option_index: optionIndex })
                        });
                        const rawText = await r.text();
                        let data = {};
                        try { data = rawText ? JSON.parse(rawText) : {}; } catch (_) {}

                        if (!r.ok) {
                            // If contest is already completed or inactive, finish contest gracefully
                            // Only auto-finish if the server confirms the attempt was already completed
                        if (data.detail && data.detail.includes('already completed')) {
                            finishRace(data);
                            return;
                        }
                            const errMsg = data.detail || (r.status ? `Server response error (${r.status})` : 'Network error');
                            throw new Error(errMsg);
                        }
                        if (data.completed || isLast) {
                            finishRace(data);
                        }
                        return;
                    } catch (err) {
                        attempts++;
                        if (attempts >= 3) {
                            console.error('Race answer save error:', err);
                            const status = document.getElementById('race_payment_status');
                            if (status && !raceFinished) status.textContent = err.message || 'Error saving answer.';

                            if (isLast) {
                                // On the last question, verify if contest finished on server despite any packet issue
                                try {
                                    const chk = await fetch('/race/today', { headers: raceHeaders() });
                                    const chkData = await chk.json();
                                    if (chkData && chkData.attempt_status === 'completed') {
                                        finishRace({ score: chkData.leaderboard?.find(x => x.display_name)?.score });
                                        return;
                                    }
                                } catch (_) {}

                                if (!raceFinished) {
                                    const play = document.getElementById('race_play');
                                    const complete = document.getElementById('race_complete');

                                    if (play) play.hidden = false;
                                    if (complete) complete.hidden = true;

                                    if (options) {
                                        options.querySelectorAll('button').forEach(b => b.disabled = false);
                                    }

                                    delete raceAnsweredMap[questionIndex];
                                }
                            }
                            return;
                        }
                        await new Promise(res => setTimeout(res, 200));
                    }
                }
            });
        }
        function openRaceModal() { 
            if (!currentUserId || !currentUserToken) {
                requireAuthentication(openRaceModal); 
                return; 
            }
            document.getElementById('race_modal_overlay').classList.add('open'); 
            loadRaceStatus(); 
        }
        function closeRaceModal() { clearInterval(raceTimer); document.getElementById('race_modal_overlay').classList.remove('open'); }        function openPremiumModal() {
            if (!requireAuthentication(openPremiumModal)) return;
            document.getElementById('premium_modal_overlay').classList.add('open');
        }

        function openMockInterviewModal() {
            const overlay = document.getElementById('mock_interview_modal_overlay');
            if (!overlay) return;
            overlay.classList.add('open');
            document.body.style.overflow = 'hidden';
        }

        function closeMockInterviewModal() {
            stopMockInterviewSpeech();
            const overlay = document.getElementById('mock_interview_modal_overlay');
            if (!overlay || !overlay.classList.contains('open')) return;
            overlay.classList.remove('open');
            document.body.style.overflow = '';
            const trigger = document.getElementById('mock_interview_card') || document.querySelector('.mock-interview-cta button');
            if (trigger) trigger.focus();
        }

        function closePremiumModal() {
            document.getElementById('premium_modal_overlay').classList.remove('open');
        }
        function openConsultation() {
            if (window.location.pathname !== '/consultation') {
                // navigating from another page — guard then redirect
                if (!requireAuthentication(openConsultation)) return;
                window.location.assign('/consultation');
                return;
            }
            // already on /consultation: auth resolved by DOMContentLoaded before this call
            if (!currentUserId) { requireAuthentication(openConsultation); return; }
            document.body.classList.add('consultation-active');
            const shell = document.querySelector('.consultation-shell');
            if (shell) shell.setAttribute('aria-hidden', 'false');
            document.getElementById('user_input_field')?.focus();
        }

        function closeConsultation() {
            loadRaceStatus();
        refreshRaceResultCard();
        if (window.location.pathname === '/consultation') {
                window.location.assign('/');
                return;
            }
            document.body.classList.remove('consultation-active');
            const shell = document.querySelector('.consultation-shell');
            if (shell) shell.setAttribute('aria-hidden', 'true');
        }

        function openRoadmapModal(jobId) {
            const job = _jobRegistry[jobId];
            if (!job) { console.warn('Roadmap: job not found for id', jobId); return; }
            trackRaceEvent('roadmap_opened', { title: job.title || '' });
            const title = job.title || 'Role';
            const guide = Array.isArray(job.prep_guide) ? job.prep_guide : [];

            document.getElementById('roadmap_modal_title').textContent = '3-Week Preparation Roadmap';
            document.getElementById('roadmap_modal_subtitle').textContent = title;
            const list = document.getElementById('roadmap_modal_list');

            if (guide.length === 0) {
                list.innerHTML = `<div class="roadmap-empty-state">
                    No roadmap was generated for this role yet. Try starting a consultation
                    and asking: <em>"Give me a 3-week prep guide for ${escapeHtml(title)}."</em>
                </div>`;
            } else {
                list.innerHTML = guide.map((item, index) => {
                    // Strip any leading "Week N:" or "Week N -" redundant prefix from LLM string
                    let cleanItem = String(item).replace(/^Week\s*\d+\s*[:\-–]\s*/i, '').trim();

                    // Split into distinct milestones/sub-tasks on commas, semicolons, or " and "
                    const rawParts = cleanItem.split(/(?:;|and|,\s*(?=[A-Za-z0-9]))/i);

                    const bullets = rawParts
                        .map(p => p.trim())
                        .filter(p => p.length > 0)
                        .map(p => {
                            // Strip leftover punctuation or "and " at beginning
                            let s = p.replace(/^and\s+/i, '').replace(/^[.,\-–]\s*/, '').trim();
                            // Ensure proper capitalization of first letter
                            if (s.length > 0) {
                                s = s.charAt(0).toUpperCase() + s.slice(1);
                            }
                            return s;
                        })
                        .filter(p => p.length > 0);

                    const bulletsHtml = (bullets.length > 0 ? bullets : [cleanItem])
                        .map(b => `<li>${escapeHtml(b)}</li>`)
                        .join('');

                    return `
                        <div class="roadmap-week-card">
                            <div class="roadmap-card-header">
                                <span class="roadmap-week-badge">Week ${index + 1}</span>
                            </div>
                            <ul class="roadmap-card-bullets">
                                ${bulletsHtml}
                            </ul>
                        </div>
                    `;
                }).join('');
            }
            document.getElementById('roadmap_modal_overlay').classList.add('open');
        }

        function closeRoadmapModal() {
            document.getElementById('roadmap_modal_overlay').classList.remove('open');
        }


        async function deleteCandidateAccount() {
            if (!currentUserId) return;
            const confirmDelete = window.confirm("Are you sure you want to permanently delete your candidate profile, consultation sessions, and usage records? This cannot be undone.");
            if (!confirmDelete) return;

            try {
                const res = await fetch(`/profile/${currentUserId}`, {
                    method: 'DELETE',
                    headers: getAuthHeaders()
                });
                if (res.ok) {
                    alert("Your profile and consultation data have been permanently deleted.");
                    closeProfileModal();
                    signOutUser();
                    window.location.reload();
                } else {
                    const err = await res.json().catch(() => ({}));
                    alert("Could not delete account: " + (err.detail || "Server error"));
                }
            } catch (e) {
                alert("Account deletion failed: " + e.message);
            }
        }
        /* ===== CHAT DISPATCH ===== */
        function submitHeroPrompt() {
            const input = document.getElementById('hero_prompt_input');
            const val = input ? input.value.trim() : '';
            if (!val) return;
            input.value = '';
            sendQuickPrompt(val);
        }

        function sendQuickPrompt(promptText) {
            document.getElementById('user_input_field').value = promptText;
            submitMessage();
            const target = document.getElementById('app_workspace');
            if (target) target.scrollIntoView({ behavior: 'smooth' });
        }

        let _submittingMessage = false;
        async function submitMessage() {
            if (_submittingMessage) return;
            const inputEl = document.getElementById('user_input_field');
            const pendingText = inputEl ? inputEl.value.trim() : '';
            if (!currentUserId && pendingText) {
                sessionStorage.setItem('hkd_pending_prompt', JSON.stringify({ text: pendingText, ts: Date.now() }));
            }
            if (!requireAuthentication(submitMessage)) return;
            let savedPrompt = '';
            try {
                const raw = sessionStorage.getItem('hkd_pending_prompt');
                if (raw) {
                    const parsed = JSON.parse(raw);
                    if (parsed && parsed.text && (Date.now() - (parsed.ts || 0)) <= 30 * 60 * 1000) {
                        savedPrompt = parsed.text;
                    }
                }
            } catch {}
            const text = (inputEl ? inputEl.value.trim() : '') || savedPrompt.trim();
            if (!text) return;
            sessionStorage.removeItem('hkd_pending_prompt');
            _submittingMessage = true;
            if (!currentSessionId) trackRaceEvent('first_message_sent');

            inputEl.value = '';
            renderUserMessage(text);
            scrollStreamToBottom();

            const loadingId = renderLoadingCard();
            scrollStreamToBottom();

            const sendBtn = document.getElementById('btn_send_action');
            sendBtn.disabled = true;

            try {
                const res = await fetch('/chat', {
                    method: 'POST',
                    headers: getAuthHeaders(),
                    body: JSON.stringify({
                        user_input: text,
                        session_id: currentSessionId,
                        user_id: currentUserId
                    })
                });

                removeLoadingCard(loadingId);

                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    throw new Error(err.detail || `Server returned error ${res.status}`);
                }

                const data = await res.json();
                currentSessionId = data.session_id;
                localStorage.setItem('career_bot_session_id', currentSessionId);

                renderAssistantMessage(data.message, data);
                scrollStreamToBottom();
                loadSessions();
            } catch (err) {
                removeLoadingCard(loadingId);
                const isDailyLimit = err.message.includes('Daily limit reached') || err.message.includes('3 free AI consultations') || err.message.includes('Daily AI capacity');
                const errMsg = isDailyLimit ? 'Daily limit reached. Come back tomorrow for new openings.' : 'An error occurred during talent assessment: ' + err.message + '. Please retry.';
                renderAssistantMessage(errMsg, { daily_limit_reached: true });
                scrollStreamToBottom();
            } finally {
                _submittingMessage = false;
                sendBtn.disabled = false;
                document.getElementById('user_input_field').focus();
            }
        }

        function updateConversationVisibility() {
            const stream = document.getElementById('messages_stream');
            const hero = document.getElementById('center_empty_hero');
            if (!hero || !stream) return;
            const hasMessages = stream.children.length > 0;
            if (hasMessages) {
                hero.classList.add('hero-hidden');
            } else {
                hero.classList.remove('hero-hidden');
            }
        }

        /* ===== MESSAGE RENDERERS ===== */
        function renderUserMessage(text) {
            const stream = document.getElementById('messages_stream');
            const row = document.createElement('div');
            row.className = 'message-row user';
            row.innerHTML = `
                <div class="msg-bubble-user">${escapeHtml(text)}</div>
            `;
            stream.appendChild(row);
            updateConversationVisibility();
        }

        function renderAssistantMessage(message, extra = {}, isHistoryReplay = false) {
            const stream = document.getElementById('messages_stream');
            const row = document.createElement('div');
            row.className = 'message-row assistant';

            const hasInterests = Array.isArray(extra.interests) && extra.interests.length > 0;
            const hasOpenJobs = Array.isArray(extra.open_jobs) && extra.open_jobs.length > 0;
            const hasLegacyJobs = Array.isArray(extra.job_titles) && extra.job_titles.length > 0;

            let insightsHtml = '';

            let jobsHtml = '';
            if (hasOpenJobs) {
                if (!isHistoryReplay) trackRaceEvent('results_viewed', { count: extra.open_jobs.length });
                // ── Client-side pagination (4 → +2 → +2 → limit message) ──────────────
                // Register every job in the registry keyed by a stable id so the
                // roadmap button can look up the full object without JSON-in-HTML tricks.
                const batchJobs = extra.open_jobs;
                batchJobs.forEach((job, i) => {
                    const jid = 'job_' + Date.now() + '_' + i;
                    job._registryId = jid;
                    _jobRegistry[jid] = job;
                });

                // Reset pagination state for this batch
                _jobPageState.allJobs      = batchJobs;
                _jobPageState.visibleCount = 0;
                _jobPageState.gridEl       = null;
                _jobPageState.footerEl     = null;

                const initialVisible = Math.min(JOB_PAGE_INITIAL, batchJobs.length);
                _jobPageState.visibleCount = initialVisible;
                if (!isHistoryReplay) {
                    _jobPageState.sessionTotal = (_jobPageState.sessionTotal || 0) + initialVisible;
                }

                const visibleNow = batchJobs.slice(0, initialVisible);
                const cardsHtml  = visibleNow.map(job => _buildJobCardHtml(job)).join('');

                const hasMore = batchJobs.length > initialVisible;
                const overLimit = (_jobPageState.sessionTotal || 0) >= JOB_PAGE_MAX;
                const footerId = 'jobs_footer_' + Date.now();

                let footerHtml;
                if (extra.daily_limit_reached || extra.remaining_requests === 0) {
                    footerHtml = _buildLimitBanner();
                } else if (hasMore && !overLimit) {
                    footerHtml = `<button type="button" class="btn-show-more-jobs" id="${footerId}" onclick="showMoreJobs('${footerId}')">Show More Openings (+2)</button>`;
                } else if (overLimit) {
                    footerHtml = _buildLimitBanner();
                } else {
                    footerHtml = '';
                }

                jobsHtml = `
                    <div class="open-jobs-section">
                        <div class="jobs-section-heading">
                            Curated Open Positions &amp; Roles
                        </div>
                        <div class="job-cards-grid" id="jobs_grid_${Date.now()}">
                            ${cardsHtml}
                        </div>
                        <div class="jobs-footer-slot" id="${footerId}_slot">
                            ${footerHtml}
                        </div>
                    </div>
                `;
            } else if (hasLegacyJobs) {
                const listItems = extra.job_titles.map(title => `
                    <div class="job-card" style="padding:10px 14px;">
                        <div style="font-weight:600; color:#fff; font-size:0.86rem; margin-bottom:6px;">${escapeHtml(title)}</div>
                        <a href="https://www.linkedin.com/jobs/search/?keywords=${encodeURIComponent(title)}&location=India&f_TPR=r604800" target="_blank" rel="noopener noreferrer" class="btn-apply-job">
                            <span>View Openings</span>
                            <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M19 19H5V5h7V3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7h-2v7zM14 3v2h3.59l-9.83 9.83 1.41 1.41L19 6.41V10h2V3h-7z"/></svg>
                        </a>
                    </div>
                `).join('');

                jobsHtml = `
                    <div class="open-jobs-section">
                        <div class="jobs-section-heading">Recommended Role Opportunities</div>
                        <div class="job-cards-grid">${listItems}</div>
                    </div>
                `;
            }

                const isLimitText = message.includes('Daily limit reached');
                row.innerHTML = `
                    <div class="msg-sender-icon hk-bot-avatar" title="HireKrkeDekho AI Advisor">
                        <img src="/static/hira-orb.png" alt="HK" class="bot-logo-img">
                    </div>
                    <div class="msg-body-wrapper">
                        <div class="msg-card-assistant">
                            <div class="msg-assistant-meta">
                                <span class="assistant-name">Career Advisor</span>
                            </div>
                            <div class="msg-text-main ${isLimitText ? 'daily-limit-text' : ''}">${escapeHtml(message)}</div>
                            ${insightsHtml}
                            ${jobsHtml}
                        </div>
                    </div>
                `;

            stream.appendChild(row);
            updateConversationVisibility();
        }

        function renderLoadingCard() {
            const stream = document.getElementById('messages_stream');
            const id = 'loader_' + Date.now();
            const row = document.createElement('div');
            row.id = id;
            row.className = 'message-row assistant';
            row.innerHTML = `
                <div class="msg-sender-icon hk-bot-avatar">
                    <img src="/static/hira-orb.png" alt="HK" class="bot-logo-img">
                </div>
                <div class="msg-body-wrapper">
                    <div class="msg-card-assistant" style="padding:14px 18px;">
                        <div class="typing-loader"><span></span><span></span><span></span></div>
                    </div>
                </div>
            `;
            stream.appendChild(row);
            updateConversationVisibility();
            return id;
        }

        function removeLoadingCard(id) {
            const el = document.getElementById(id);
            if (el) el.remove();
            updateConversationVisibility();
        }

        function scrollStreamToBottom() {
            const scrollWrap = document.getElementById('center_scroll_wrapper');
            if (scrollWrap) {
                scrollWrap.scrollTop = scrollWrap.scrollHeight;
            }
            const stream = document.getElementById('messages_stream');
            if (stream) {
                stream.scrollTop = stream.scrollHeight;
            }
        }

        function toggleMobileSidebar() {
            const rail = document.getElementById('consultation_left_rail');
            const backdrop = document.getElementById('sidebar_backdrop_overlay');
            if (rail) {
                const isOpen = rail.classList.toggle('mobile-open');
                if (backdrop) {
                    backdrop.classList.toggle('active', isOpen);
                }
            }
        }

        function toggleSiteMobileNav() {
            const nav = document.getElementById('site_nav_links');
            const overlay = document.getElementById('site_nav_drawer_overlay');
            const btn = document.getElementById('site_mobile_menu_btn');
            if (nav) {
                const isOpen = nav.classList.toggle('mobile-nav-open');
                if (overlay) overlay.classList.toggle('open', isOpen);
                if (btn) btn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
                document.body.style.overflow = isOpen ? 'hidden' : '';
            }
        }

        function closeSiteMobileNav() {
            const nav = document.getElementById('site_nav_links');
            const overlay = document.getElementById('site_nav_drawer_overlay');
            const btn = document.getElementById('site_mobile_menu_btn');
            if (nav) nav.classList.remove('mobile-nav-open');
            if (overlay) overlay.classList.remove('open');
            if (btn) btn.setAttribute('aria-expanded', 'false');
            document.body.style.overflow = '';
        }

        window.addEventListener('pagehide', () => {
            if (window.InterviewTTS && typeof window.InterviewTTS.stop === 'function') {
                window.InterviewTTS.stop();
            }
        });
        window.addEventListener('beforeunload', () => {
            if (window.InterviewTTS && typeof window.InterviewTTS.stop === 'function') {
                window.InterviewTTS.stop();
            }
        });

        // Close drawers and modals on Escape key
        window.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                closeMockInterviewModal();
                closeSiteMobileNav();
                if (document.getElementById('auth_modal_overlay')?.classList.contains('open')) closeAuthModal();
                if (document.getElementById('profile_modal_overlay')?.classList.contains('open')) closeProfileModal();
                const rail = document.getElementById('consultation_left_rail');
                const railBackdrop = document.getElementById('sidebar_backdrop_overlay');
                if (rail && rail.classList.contains('mobile-open')) {
                    rail.classList.remove('mobile-open');
                    if (railBackdrop) railBackdrop.classList.remove('active');
                }
            }
        });

        /* ===== JOB CARD HELPERS ===== */
        function _buildJobCardHtml(job) {
            const skillsPills = Array.isArray(job.skills_required)
                ? job.skills_required.map(s => `<span class="job-skill-chip">${escapeHtml(s)}</span>`).join('')
                : '';
            const applyUrl = job.apply_url
                || `https://www.linkedin.com/jobs/search/?keywords=${encodeURIComponent(job.title)}&location=India&f_TPR=r604800`;
            const jid = job._registryId;
            return `
                <div class="job-card">
                    <div class="job-card-body">
                        <div class="job-card-top">
                            <div class="job-role-title">${escapeHtml(job.title)}</div>
                            ${job.salary_range ? `
                                <div class="job-salary-tag">&#8377;&nbsp;${escapeHtml(job.salary_range.replace(/^\$+\s*/, ''))}</div>` : ''}
                        </div>
                        <div class="job-company-meta">
                            <span class="meta-item">India &middot; ${escapeHtml(job.job_type || 'Hybrid')}</span>
                        </div>
                        ${job.description ? `<div class="job-desc-snippet">${escapeHtml(job.description)}</div>` : ''}
                        ${skillsPills ? `<div class="job-skills-list">${skillsPills}</div>` : ''}
                    </div>
                    <div class="job-card-actions">
                        <button type="button" class="btn-job-action btn-roadmap"
                                onclick="openRoadmapModal('${jid}')">
                            3-Week Roadmap
                        </button>
                        <a href="${escapeHtml(applyUrl)}" target="_blank" rel="noopener noreferrer" class="btn-job-action btn-linkedin">
                            <span>View on LinkedIn</span>
                            <svg class="icon icon-sm" viewBox="0 0 24 24">
                                <path d="M19 19H5V5h7V3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7h-2v7zM14 3v2h3.59l-9.83 9.83 1.41 1.41L19 6.41V10h2V3h-7z"/>
                            </svg>
                        </a>
                    </div>
                </div>`;
        }

        function _buildLimitBanner() {
            if (['localhost', '127.0.0.1'].includes(window.location.hostname)) return '';
            return `<div class="daily-limit-banner">
                <span class="limit-emoji">😅</span>
                <div class="limit-text">
                    <strong>Oops! You've explored all today's opportunities!</strong> Your next batch will be ready tomorrow — come back and discover more!
                </div>
            </div>`;
        }

        function showMoreJobs(footerId) {
            const state = _jobPageState;
            const nextBatch = state.allJobs.slice(state.visibleCount, state.visibleCount + JOB_PAGE_STEP);
            if (nextBatch.length === 0) {
                _replaceFooter(footerId, _buildLimitBanner());
                return;
            }

            // Append cards to the grid – find grid sibling of footer slot
            const footerSlot = document.getElementById(footerId + '_slot');
            if (!footerSlot) return;
            const section = footerSlot.closest('.open-jobs-section');
            const grid = section ? section.querySelector('.job-cards-grid') : null;
            if (grid) {
                nextBatch.forEach(job => {
                    const tmp = document.createElement('div');
                    tmp.innerHTML = _buildJobCardHtml(job).trim();
                    const card = tmp.firstElementChild;
                    if (card) {
                        card.style.opacity = '0';
                        card.style.transform = 'translateY(12px)';
                        grid.appendChild(card);
                        requestAnimationFrame(() => {
                            card.style.transition = 'opacity 0.35s ease, transform 0.35s ease';
                            card.style.opacity = '1';
                            card.style.transform = 'translateY(0)';
                        });
                    }
                });
            }

            state.visibleCount += nextBatch.length;
            state.sessionTotal += nextBatch.length;

            const remaining = state.allJobs.length - state.visibleCount;
            const overLimit  = state.sessionTotal >= JOB_PAGE_MAX;

            if (remaining <= 0 || overLimit) {
                _replaceFooter(footerId, _buildLimitBanner());
            } else {
                _replaceFooter(footerId, `<button type="button" class="btn-show-more-jobs" onclick="showMoreJobs('${footerId}')">Show More Openings (+2)</button>`);
            }
        }

        function _replaceFooter(footerId, html) {
            const slot = document.getElementById(footerId + '_slot');
            if (slot) slot.innerHTML = html;
        }

                function escapeHtml(str) {
            if (str === null || str === undefined) return '';
            return String(str)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#039;');
        }
        loadRaceStatus();
        refreshRaceResultCard();


        /* ===== ANTIGRAVITY-INSPIRED CURSOR BACKGROUND INTERACTION ===== */
        (function initAntigravityCursor() {
            if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

            const canvas = document.createElement('canvas');
            canvas.className = 'cursor-canvas-bg';
            const orb = document.createElement('div');
            orb.className = 'cursor-glow-orb';
            document.body.prepend(canvas);
            document.body.prepend(orb);

            const ctx = canvas.getContext('2d');
            let width = (canvas.width = window.innerWidth);
            let height = (canvas.height = window.innerHeight);

            window.addEventListener('resize', () => {
                width = canvas.width = window.innerWidth;
                height = canvas.height = window.innerHeight;
            });

            const particles = [];
            let mouseX = -1000;
            let mouseY = -1000;
            let targetX = -1000;
            let targetY = -1000;

            window.addEventListener('pointermove', (e) => {
                targetX = e.clientX;
                targetY = e.clientY;

                if (Math.random() < 0.6) {
                    particles.push({
                        x: e.clientX,
                        y: e.clientY,
                        vx: (Math.random() - 0.5) * 0.8,
                        vy: (Math.random() - 0.5) * 0.8,
                        size: Math.random() * 2 + 1,
                        alpha: 0.7,
                        color: Math.random() > 0.5 ? '99, 102, 241' : '6, 182, 212'
                    });
                }
            });

            function animate() {
                mouseX += (targetX - mouseX) * 0.12;
                mouseY += (targetY - mouseY) * 0.12;
                orb.style.transform = `translate3d(${mouseX}px, ${mouseY}px, 0)`;

                ctx.clearRect(0, 0, width, height);

                for (let i = particles.length - 1; i >= 0; i--) {
                    const p = particles[i];
                    p.x += p.vx;
                    p.y += p.vy;
                    p.alpha -= 0.015;

                    if (p.alpha <= 0) {
                        particles.splice(i, 1);
                        continue;
                    }

                    ctx.beginPath();
                    ctx.arc(p.x, p.y, p.size, 0, Math.PI * 2);
                    ctx.fillStyle = `rgba(${p.color}, ${p.alpha})`;
                    ctx.shadowColor = `rgba(${p.color}, 0.5)`;
                    ctx.shadowBlur = 6;
                    ctx.fill();
                }

                requestAnimationFrame(animate);
            }
            requestAnimationFrame(animate);
        })();

    /* ===== TOAST NOTIFICATIONS ===== */
    function showToast(message, type = 'info', duration = 4000) {
        const container = document.getElementById('toast_container');
        if (!container) return;

        const toast = document.createElement('div');
        toast.className = `toast toast-${type} toast-enter`;
        toast.innerHTML = `
            <span class="toast-title">${type === 'success' ? 'Success' : type === 'error' ? 'Error' : type === 'warning' ? 'Warning' : 'Info'}</span>
            <span class="toast-message">${escapeHtml(message)}</span>
            <button class="toast-close" onclick="this.parentElement.remove()" aria-label="Dismiss"><svg class="icon" viewBox="0 0 24 24"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z" fill="currentColor"/></svg></button>
        `;

        container.appendChild(toast);

        if (duration > 0) {
            setTimeout(() => {
                toast.style.opacity = '0';
                toast.style.transform = 'translateY(10px)';
                setTimeout(() => toast.remove(), 250);
            }, duration);
        }
        return toast;
    }

    function escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }

    /* Expose globally for inline handlers */
    window.showToast = showToast;
    window.openMockInterviewModal = openMockInterviewModal;
window.closeMockInterviewModal = closeMockInterviewModal;


        // Precision Smooth Scroll for Site Header Nav Links
        document.querySelectorAll('.site-header a[href^="#"], .nav-links a[href^="#"]').forEach(anchor => {
            anchor.addEventListener('click', function (e) {
                const targetId = this.getAttribute('href');
                if (targetId && targetId !== '#') {
                    const targetEl = document.querySelector(targetId);
                    if (targetEl) {
                        e.preventDefault();
                        if (typeof closeSiteMobileNav === 'function') closeSiteMobileNav();
                        const headerEl = document.querySelector('.site-header');
                        const headerOffset = headerEl ? headerEl.getBoundingClientRect().height : (window.innerWidth <= 768 ? 72 : 84);
                        const elementPosition = targetEl.getBoundingClientRect().top;
                        const offsetPosition = elementPosition + window.pageYOffset - headerOffset;
                        window.scrollTo({
                            top: Math.max(0, offsetPosition),
                            behavior: 'smooth'
                        });
                        if (history.pushState) {
                            history.pushState(null, null, targetId);
                        } else {
                            location.hash = targetId;
                        }
                    }
                }
            });
        });


