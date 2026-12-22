"""Static, server-rendered GEO/AEO answer pages for HireKrkeDekho.

Every page uses factual descriptions only; any missing editorial details are
marked with TODO for manual review.
"""

LAST_UPDATED = "2026-12-22"

ANSWER_PAGES = {
    "roadmaps": {
        "python-developer-3-week-roadmap": {
            "section": "Roadmaps",
            "title": "Python Developer 3-Week Roadmap | HireKrkeDekho",
            "description": "A focused 3-week Python developer preparation roadmap covering core Python, APIs, SQL, testing, and interview readiness for tech roles in India.",
            "h1": "How do you prepare as a Python developer in 3 weeks?",
            "direct_answer": (
                "A 3-week Python developer roadmap splits preparation into three clear stages: "
                "core language and problem solving in Week 1, backend APIs and SQL in Week 2, "
                "and testing, deployment basics, and interview practice in Week 3. "
                "TODO: Review and adjust weekly focus areas to match your target role mix."
            ),
            "steps": [
                ("Week 1: Core Python & Problem Solving", "Review data structures, comprehensions, OOP, exceptions, and virtual environments while solving daily practice problems."),
                ("Week 2: Backend APIs & Databases", "Build a small REST API using FastAPI or Flask, connect it to PostgreSQL or SQLite, and practice SQL joins and indexing."),
                ("Week 3: Testing, Git & Interviews", "Add pytest unit tests, clean up your GitHub README, review system design basics, and practice explaining trade-offs aloud."),
            ],
            "table_headers": ["Week", "Main Focus", "Practical Output"],
            "table_rows": [
                ["Week 1", "Core Python & DSA", "Clean scripts and solved practice sets"],
                ["Week 2", "APIs & SQL", "Working CRUD API with database schema"],
                ["Week 3", "Testing & Prep", "Tested repo and mock interview notes"],
            ],
            "faqs": [
                ("Is 3 weeks enough to prepare for Python developer interviews?", "Three weeks is enough to structure revision and ship one portfolio API if you already know basic programming syntax."),
                ("Should I learn FastAPI or Django first?", "FastAPI is lightweight for building REST APIs quickly; Django is better if you need built-in admin and ORM conventions."),
                ("What database skills do interviewers check?", "Basic schema design, joins, indexes, transactions, and parameterized queries."),
                ("Do I need Docker for fresher roles?", "Knowing how to write a simple Dockerfile and run a container locally is a useful bonus, though core Python and SQL come first."),
                ("How can HireKrkeDekho help with this roadmap?", "Use Hira on /consultation to match your degree, experience, and Python skills to relevant roles and a tailored 3-week plan."),
            ],
            "related": [
                ("Fresher CS Graduate Roadmap", "/roadmaps/fresher-cs-graduate-roadmap"),
                ("How to Get Your First Tech Job in India", "/guides/how-to-get-first-tech-job-in-india"),
                ("Python & FastAPI Backend Roadmap", "/roadmap/backend-python-fastapi"),
                ("Try the AI Career Advisor", "/consultation"),
            ],
        },
        "fresher-cs-graduate-roadmap": {
            "section": "Roadmaps",
            "title": "Fresher CS Graduate Roadmap | HireKrkeDekho",
            "description": "A practical roadmap for computer science freshers in India to pick one track, build verifiable projects, and prepare for entry-level tech interviews.",
            "h1": "What roadmap should a fresher CS graduate follow to land a job?",
            "direct_answer": (
                "A fresher CS graduate should choose one primary role track, strengthen CS fundamentals "
                "(DSA, SQL, Git, OS/DBMS basics), build two small working projects, and practice timed "
                "assessments before applying consistently. TODO: Confirm any campus-specific advice to include."
            ),
            "steps": [
                ("Pick one clear track", "Choose backend, frontend, data analytics, or ML instead of listing every language on your resume."),
                ("Lock down fundamentals", "Practice arrays, strings, hash maps, basic SQL queries, HTTP concepts, and Git workflows."),
                ("Ship two real projects", "Deploy or document two projects with clear problem statements, architecture notes, and setup instructions."),
                ("Benchmark regularly", "Take timed quizzes such as the Daily Contest on HireKrkeDekho to build speed and accuracy under pressure."),
                ("Apply with tailored resumes", "Match your resume keywords and project bullets honestly to each role description."),
            ],
            "table_headers": ["Stage", "Priority", "Avoid"],
            "table_rows": [
                ["Track Selection", "1 primary stack", "Chasing 5 frameworks at once"],
                ["Projects", "2 documented repos", "Unexplained copy-paste tutorials"],
                ["Applications", "Targeted, role-matched", "Mass generic submissions"],
            ],
            "faqs": [
                ("How many programming languages should a fresher learn?", "One main language deeply (such as Python, Java, or JavaScript) plus SQL is sufficient for most entry-level roles."),
                ("Are internships mandatory before a full-time job?", "Internships help, but strong projects and clear fundamentals also qualify freshers for entry-level interviews."),
                ("What should go on a one-page fresher resume?", "Education, technical skills, two concise projects with measurable outcomes, internships if any, and GitHub/LinkedIn links."),
                ("How should I practice for timed online tests?", "Use short, daily timed quizzes to practice reading carefully and eliminating wrong options quickly."),
                ("Where can I get role recommendations for my CS degree?", "Visit HireKrkeDekho's AI Career Advisor at /consultation to enter your degree, experience, and skills."),
            ],
            "related": [
                ("Python Developer 3-Week Roadmap", "/roadmaps/python-developer-3-week-roadmap"),
                ("How to Get Your First Tech Job in India", "/guides/how-to-get-first-tech-job-in-india"),
                ("What Is the Daily Contest?", "/guides/what-is-the-daily-contest"),
                ("Meet Hira", "/hira"),
            ],
        },
    },
    "guides": {
        "how-to-get-first-tech-job-in-india": {
            "section": "Guides",
            "title": "How to Get Your First Tech Job in India | HireKrkeDekho",
            "description": "Step-by-step guide for students and freshers in India on choosing a tech role, building skills, preparing a resume, and applying strategically.",
            "h1": "How do you get your first tech job in India?",
            "direct_answer": (
                "Getting your first tech job in India starts with picking a role that fits your degree and skills, "
                "building proof of work through focused projects, practicing timed technical assessments, and "
                "applying consistently to matching openings. TODO: Add founder-authored tips or stories if desired."
            ),
            "steps": [
                ("Clarify your target role", "Align your degree, experience level, and core skills to realistic entry-level job titles."),
                ("Close the top 2–3 skill gaps", "Follow a focused 3-week roadmap to learn the specific tools missing from your current stack."),
                ("Build a clear resume", "Keep it one page, highlight projects you can defend in interviews, and verify links work."),
                ("Practice interviews & quizzes", "Rehearse explaining your projects and run timed skill checks regularly."),
                ("Track applications", "Tailor applications to matching openings and review feedback after each round."),
            ],
            "table_headers": ["Component", "What Recruiters Look For", "How to Show It"],
            "table_rows": [
                ["Core Skills", "Depth in one stack", "Clean project code & Git commits"],
                ["Problem Solving", "Clear thinking under time limits", "Consistent practice & daily contests"],
                ["Communication", "Ability to explain trade-offs", "Short README notes & mock interviews"],
            ],
            "faqs": [
                ("Do I need a CS degree to get a tech job in India?", "A CS degree helps with some campus drives, while many startups and product teams also consider non-CS and self-taught candidates with strong projects."),
                ("How long does a fresher job search usually take?", "Timelines vary widely based on skill readiness, location flexibility, and application consistency. TODO: Add editorial guidance if desired."),
                ("Should I apply to remote or hybrid roles?", "Applying across both local tech hubs and remote-friendly roles increases the number of relevant openings."),
                ("How does HireKrkeDekho help freshers?", "HireKrkeDekho pairs your degree, experience, and skills with relevant role suggestions and 3-week preparation roadmaps."),
                ("Is the AI career advisor free to try?", "TODO: Confirm current free-tier limits wording before publishing."),
            ],
            "related": [
                ("Fresher CS Graduate Roadmap", "/roadmaps/fresher-cs-graduate-roadmap"),
                ("AI Mock Interview for Freshers", "/guides/ai-mock-interview-for-freshers"),
                ("What Is the Daily Contest?", "/guides/what-is-the-daily-contest"),
                ("Open AI Career Advisor", "/consultation"),
            ],
        },
        "ai-mock-interview-for-freshers": {
            "section": "Guides",
            "title": "AI Mock Interview for Freshers | HireKrkeDekho",
            "description": "Learn how resume-based AI mock interviews help freshers practice technical explanations, reduce interview anxiety, and identify skill gaps.",
            "h1": "How do AI mock interviews help freshers prepare?",
            "direct_answer": (
                "AI mock interviews let freshers practice answering questions tailored to their own resume "
                "in a low-pressure environment before facing live recruiters. On HireKrkeDekho, the mock "
                "interview workflow starts with uploading a PDF, DOCX, or TXT resume to extract skills and "
                "projects. TODO: Note current availability/launch status for users."
            ),
            "steps": [
                ("Upload your resume", "Provide a clean PDF, DOCX, or TXT resume with your projects, skills, and education."),
                ("Review extracted skills", "Check that your core languages, frameworks, and tools are captured accurately."),
                ("Practice explaining projects", "Walk through why you chose each tool, what broke, and how you tested your code."),
                ("Note weak areas", "Turn repeated hesitation points into short revision tasks for your next study week."),
            ],
            "table_headers": ["Prep Method", "Best For", "Limitation"],
            "table_rows": [
                ["Solo reading", "Learning definitions", "No active speaking practice"],
                ["AI mock interview", "Frequent, resume-based practice", "Not a substitute for real recruiter feedback"],
                ["Peer mock interview", "Conversational timing", "Harder to schedule regularly"],
            ],
            "faqs": [
                ("Which resume formats are supported?", "PDF, DOCX, and TXT files are supported in the mock interview setup page."),
                ("Can AI mock interviews replace real interviews?", "No. They are designed as a practice tool to help you organize answers and spot gaps."),
                ("What should freshers prepare before starting?", "Have a clear 60-second introduction and be ready to explain one or two projects end-to-end."),
                ("Is my resume stored permanently?", "TODO: Confirm exact resume retention policy wording with your Privacy Policy."),
                ("Where can I find the mock interview page?", "Visit /hira or /mock-interview on HireKrkeDekho."),
            ],
            "related": [
                ("How to Get Your First Tech Job in India", "/guides/how-to-get-first-tech-job-in-india"),
                ("Python Developer 3-Week Roadmap", "/roadmaps/python-developer-3-week-roadmap"),
                ("What Is the Daily Contest?", "/guides/what-is-the-daily-contest"),
                ("Try Hira", "/hira"),
            ],
        },
        "what-is-the-daily-contest": {
            "section": "Guides",
            "title": "What Is the Daily Contest? | HireKrkeDekho",
            "description": "Everything about HireKrkeDekho's Daily Contest: 15 rapid-fire tech questions, 15 seconds per question, daily topics, and live leaderboards.",
            "h1": "What is the HireKrkeDekho Daily Contest?",
            "direct_answer": (
                "The HireKrkeDekho Daily Contest is a free, rapid-fire technical benchmark with 15 questions "
                "and 15 seconds per question. It tests accuracy and speed across daily engineering topics "
                "and ranks participants on a live leaderboard."
            ),
            "steps": [
                ("Sign in and enter the contest", "Open the Daily Contest section on the homepage and click Enter Contest."),
                ("Answer 15 timed questions", "Each question gives you 15 seconds on the clock—read carefully and select the best option."),
                ("Submit and see your rank", "After the 15th question, your score and completion time are ranked on the live leaderboard."),
                ("Review the leaderboard", "Check the leaderboard page to compare your daily performance over the past 7 days."),
            ],
            "table_headers": ["Feature", "Detail"],
            "table_rows": [
                ["Questions per contest", "15 rapid-fire questions"],
                ["Time per question", "15 seconds"],
                ["Ranking", "Score and completion time on live leaderboard"],
                ["Leaderboard window", "Last 7 days view on /race/leaderboard/page"],
            ],
            "faqs": [
                ("How many questions are in the Daily Contest?", "There are 15 rapid-fire multiple-choice questions per daily contest."),
                ("How much time do I get per question?", "Each question has a 15-second countdown timer."),
                ("How are rankings decided?", "Rankings are based on your score and completion time shown on the live leaderboard."),
                ("Can I play more than once a day?", "Each signed-in user gets one official attempt per daily contest date."),
                ("Where can I view the leaderboard?", "Visit /race/leaderboard/page to see the current standings."),
            ],
            "related": [
                ("View Daily Contest Leaderboard", "/race/leaderboard/page"),
                ("Fresher CS Graduate Roadmap", "/roadmaps/fresher-cs-graduate-roadmap"),
                ("How to Get Your First Tech Job in India", "/guides/how-to-get-first-tech-job-in-india"),
                ("Try the AI Career Advisor", "/consultation"),
            ],
        },
    },
}
