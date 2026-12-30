from datetime import datetime
import io
import re
import unicodedata
import zipfile

_CONTROL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
# Non-breaking spaces (and the narrow variant) are treated as ordinary spaces.
_NON_BREAKING_SPACE_RE = re.compile(r'[\u00a0\u202f]')
# Any horizontal whitespace except the line break itself.
_HORIZONTAL_WS_RE = re.compile(r'[^\S\n]+')
# Match standard bullet glyphs as well as '?' / '\ufffd' replacement chars from PDF encoding.
_BULLET_PREFIX_RE = re.compile(r'^(?:[•◦▪▫‣⁃*-]|(?:\?|\ufffd)(?=\s))\s*')


def _strip_bullet_prefix(line: str) -> str:
    return _BULLET_PREFIX_RE.sub('', line).strip()

_IMAGE_EXTENSIONS = {
    '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp', '.tiff', '.tif', '.emf', '.wmf', '.svg', '.ico'
}
_VIDEO_EXTENSIONS = {
    '.mp4', '.mov', '.avi', '.mkv', '.webm', '.wmv', '.flv', '.m4v', '.mpeg', '.mpg', '.3gp'
}

# Match emojis and emoji presentation sequences while preserving ordinary punctuation and resume bullets
# such as • (U+2022), ◦ (U+25E6), ▪ (U+25AA), ✓ (U+2713), ✔ (U+2714), ➢ (U+27A2), ₹ (U+20B9), – (U+2013), — (U+2014).
_EMOJI_RE = re.compile(
    '['
    '\U0001F1E6-\U0001F1FF'
    '\U0001F300-\U0001F5FF'
    '\U0001F600-\U0001F64F'
    '\U0001F680-\U0001F6FF'
    '\U0001F700-\U0001F77F'
    '\U0001F780-\U0001F7FF'
    '\U0001F800-\U0001F8FF'
    '\U0001F900-\U0001F9FF'
    '\U0001FA00-\U0001FA6F'
    '\U0001FA70-\U0001FAFF'
    '\U0001F004\U0001F0CF'
    '\u2600-\u2605\u260E\u2611\u2614-\u2615\u2618\u261D\u2620\u2622-\u2623'
    '\u2626\u262A\u262E-\u262F\u2638-\u263A\u2640\u2642\u2648-\u2653'
    '\u2660\u2663\u2665-\u2666\u2668\u267B\u267E-\u267F\u2692-\u2697'
    '\u2699\u269B-\u269C\u26A0-\u26A1\u26AA-\u26AB\u26B0-\u26B1'
    '\u26BD-\u26BE\u26C4-\u26C5\u26C8\u26CE-\u26CF\u26D1\u26D3-\u26D4'
    '\u26E9-\u26EA\u26F0-\u26F5\u26F7-\u26FA\u26FD'
    '\u2702\u2705\u2708-\u270D\u270F\u2712\u2716\u271D\u2721\u2728'
    '\u2733-\u2734\u2744\u2747\u274C\u274E\u2753-\u2755\u2757'
    '\u2763-\u2764\u2795-\u2797\u27A1\u27B0\u27BF'
    '\u2B50\u2B55\u231A-\u231B\u23E9-\u23F3\u23F8-\u23FA'
    '\uFE0F\u20E3'
    ']'
)

_SECTION_ALIASES: dict[str, tuple[str, ...]] = {
    'education': (
        'education',
        'academic background',
        'academic qualifications',
        'academic qualification',
        'academic details',
        'academics',
        'educational background',
        'educational qualifications',
        'educational qualification',
        'education details',
        'qualifications',
        'qualification',
    ),
    'skills': (
        'skills',
        'technical skills',
        'core skills',
        'key skills',
        'core competencies',
        'technologies',
        'tech stack',
        'additional skills',
        'additional skill',
        'skills & abilities',
        'skills and abilities',
        'technical proficiencies',
        'technical competencies',
        'technical expertise',
        'professional skills',
        'areas of expertise',
        'area of expertise',
        'programming languages',
        'tools & technologies',
        'tools and technologies',
        'competencies',
        'key competencies',
        'proficiencies',
        'skillset',
        'technical skillset',
        'skills & expertise',
        'skills and expertise',
        'core competencies & technical skills',
        'core competencies and technical skills',
        'skill highlights',
        'technical qualifications',
        'software skills',
        'computer skills',
        'it skills',
        'technical knowledge',
    ),
    'projects': (
        'projects',
        'project',
        'academic projects',
        'personal projects',
        'key projects',
        'project experience',
        'selected projects',
        'relevant projects',
        'major projects',
        'technical projects',
    ),
    'experience': (
        'experience',
        'work experience',
        'working experience',
        'professional experience',
        'employment',
        'employment history',
        'career history',
        'work history',
        'professional background',
        'relevant experience',
        'relevant work experience',
        'professional work experience',
        'work & experience',
        'experience & employment',
        'employment record',
        'employment records',
        'employment details',
        'work background',
        'career background',
    ),
    'internships': (
        'internships',
        'internship',
        'internship experience',
        'industrial training',
    ),
    'summary': (
        'summary',
        'professional summary',
        'profile',
        'career objective',
        'objective',
        'about me',
        'executive summary',
        'personal profile',
        'highlights',
        'career highlights',
        'professional highlights',
        'summary of qualifications',
        'qualifications summary',
        'executive profile',
        'overview',
        'professional overview',
        'background summary',
    ),
    'certifications': (
        'certifications',
        'certificates',
        'licenses & certifications',
        'licenses and certifications',
        'achievements',
        'awards',
        'certifications & achievements',
        'certifications and achievements',
        'leadership & achievements',
        'leadership and achievements',
        'leadership',
        'positions of responsibility',
        'awards & achievements',
        'awards and achievements',
        'honors and awards',
        'honours and awards',
        'extracurricular activities',
        'extracurriculars',
    ),
    'contact': (
        'contact',
        'contact details',
        'contact information',
        'personal details',
    ),
    'volunteering': (
        'volunteering',
        'volunteer experience',
        'volunteer work',
        'community service',
    ),
    'publications': (
        'publications',
    ),
}

_CORE_RESUME_SECTIONS = {
    'education',
    'skills',
    'projects',
    'experience',
    'internships',
    'summary',
    'certifications',
}

_HEADING_PREFIX_RE = re.compile(r'^(?:[•◦▪▫‣⁃*~–—#=_\t]+|\d+[\.\)]\s*|\([0-9a-zA-Z]+\)\s*)')

_HEADING_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        section,
        re.compile(
            r'^(?:' + '|'.join(re.escape(alias) for alias in aliases) + r')\s*(?:[:\-–—]\s*(?P<inline>.*))?$',
            re.IGNORECASE,
        ),
    )
    for section, aliases in _SECTION_ALIASES.items()
]

# Maps space-collapsed section aliases (e.g. "technicalskills") back to canonical alias form
# so OCR-spaced headings like "E D U C A T I O N" or "T E C H N I C A L S K I L L S" match.
_OCR_SPACED_HEADING_MAP: dict[str, str] = {
    re.sub(r'\s+', '', alias).lower(): alias
    for aliases in _SECTION_ALIASES.values()
    for alias in aliases
}

_YEAR_RE = re.compile(r'\b(19\d{2}|20[0-3]\d)\b')
_YEAR_RANGE_RE = re.compile(r'\b(19\d{2}|20[0-3]\d)\s*(?:-|–|—|to)\s*(19\d{2}|20[0-3]\d|\d{2})\b', re.IGNORECASE)
_DEGREE_HINT_RE = re.compile(
    r'\b(?:b\.?\s*tech|b\.?\s*e\.?|b\.?\s*sc|m\.?\s*tech|m\.?\s*sc|mca|bca|mba|bba|ph\.?\s*d|'
    r'bachelor|master|diploma|university|college|institute|graduat(?:e|ed|ing|ion)|class of)\b',
    re.IGNORECASE,
)
_EDUCATION_NOISE_RE = re.compile(
    r'(?:(?:higher|senior)\s+secondary|\b(?:cse|ece|eee|mech|civil|mpc|bipc|cec|mec|ssc|hsc|cbse|icse|intermediate|'
    r'high\s+school|junior\s+college|schooling|cgpa|sgpa|gpa|percentage|class\s+(?:x|xii|10|12)|10th|12th)\b)',
    re.IGNORECASE,
)
_PURSUING_HINT_RE = re.compile(
    r'\b(?:pursuing|studying|expected|ongoing|present|current(?:ly)?|enrolled|attending|in[\s-]progress|candidate(?:\s+for)?)\b',
    re.IGNORECASE,
)
_DEGREE_COMPLETED_RE = re.compile(
    r'\b(?:graduated|degree\s+awarded|pass(?:ed)?[\s-]?out|alumnus|alumna|(?:degree|graduation)\s+completed|completed\s+(?:degree|graduation))\b',
    re.IGNORECASE,
)
_ONGOING_RANGE_RE = re.compile(
    r'\b(?:19\d{2}|20[0-3]\d)\s*(?:-|–|—|to)\s*(?:present|ongoing|current(?:ly)?|pursuing|now)\b',
    re.IGNORECASE,
)
_NO_EXPERIENCE_LINE_RE = re.compile(
    r'^(?:none|n/?a|nil|no\s+(?:prior\s+)?(?:work\s+)?experience|fresher|[-_=•*]+)$',
    re.IGNORECASE,
)
_NEGATIVE_OR_SEEKING_EXPERIENCE_RE = re.compile(
    r'\b(?:no\s+(?:prior\s+)?(?:work|internship|job)?\s*experience|'
    r'no\s+(?:prior\s+)?internships?|'
    r'(?:seeking|looking\s+for|open\s+to|interested\s+in)\s+(?:a|an)?\s*(?:internship|role|job|position|opportunity|opportunities)|'
    r'internship\s+opportunit(?:y|ies))\b',
    re.IGNORECASE,
)
_SKILL_OR_SUMMARY_CLAIM_RE = re.compile(
    r'\b(?:hands[- ]on\s+experience|experience\s+(?:in|with|using)|'
    r'work(?:ed|ing)\s+with|'
    r'proficient\s+in|skilled\s+in|familiar\s+with|knowledge\s+of|working\s+knowledge|'
    r'passionate|seeking\s+(?:a|an)?\s+role|looking\s+for|career\s+objective)\b',
    re.IGNORECASE,
)
_PROJECT_DESCRIPTION_LINE_RE = re.compile(
    r'^(?:developed|built|created|designed|implemented|engineered|trained)\s+'
    r'(?:[A-Za-z0-9_+-]+\s+)*(?:applications?|projects?|websites?|apps?|portals?|systems?|models?|pipelines?|dashboards?)\b',
    re.IGNORECASE,
)
_PROJECT_ARTIFACT_RE = re.compile(
    r'\b(?:applications?|projects?|websites?|apps?|portals?|systems?|models?|pipelines?|dashboards?|platform)\b',
    re.IGNORECASE,
)
_INTERNSHIP_RE = re.compile(
    r'\b(?:intern(?:ship)?|trainee|apprentice|co-op)\b',
    re.IGNORECASE,
)
_ROLE_CONNECTOR_RE = re.compile(
    r'\b(?:director|head|lead|vp|vice\s+president|chief|member|leader|manager|consultant|specialist|officer|partner|founder)\s+(?:of|for)\b',
    re.IGNORECASE,
)
_TITLE_LEVEL_PREFIX_RE = re.compile(
    r'\b(?:senior|sr\.?|junior|jr\.?|lead|principal|staff|chief|associate|assistant|asst\.?|head|director|vice\s+president|vp|managing|founder|co-founder)\b',
    re.IGNORECASE,
)
_BROAD_ROLE_KEYWORD_RE = re.compile(
    r'\b(?:software\s+engineer|developer|engineer|analyst|associate|'
    r'intern|internship|trainee|apprentice|apprenticeship|co-?op|'
    r'consultant|architect|lead|manager|administrator|specialist|programmer|'
    r'scientist|officer|fellow|director|head|vp|president|chief|founder|partner|'
    r'coordinator|supervisor|executive|designer|writer|recruiter|accountant|auditor|'
    r'researcher|instructor|representative|advocate|technician|practitioner|master|coach|'
    r'liaison|sre|qa|devops|sde|swe|sdet|pm|tpm|em|cto|cio|cso|ciso|cfo|ceo)\b',
    re.IGNORECASE,
)
_JOB_TITLE_RE = _BROAD_ROLE_KEYWORD_RE
_CORP_SUFFIX_RE = re.compile(
    r'\b(?:inc\b|corp\b|corporation\b|llc\b|ltd\b|limited\b|pvt\b|private\s+limited\b)',
    re.IGNORECASE,
)
_ORG_PREPOSITION_RE = re.compile(
    r'\b(?:at|@|employed\s+(?:at|by)|worked\s+at|(?:company|organization|org)\s*:)\s+[A-Z][A-Za-z0-9&]+(?:\s+[A-Z][A-Za-z0-9&]+)*\b'
)
_ORG_NAME_WITH_SUFFIX_RE = re.compile(
    r'\b[A-Z][A-Za-z0-9&]+\s+(?:Technologies|Solutions|Labs)\b'
)
_ORG_INDICATOR_RE = re.compile(
    r'\b(?:inc\b|corp\b|corporation\b|llc\b|ltd\b|limited\b|pvt\b|private\s+limited\b|'
    r'technologies\b|solutions\b|labs\b|systems\b|enterprises\b|services\b|consulting\b|'
    r'group\b|communications\b|networks\b|media\b|industries\b|energy\b|partners\b|holdings\b|'
    r'bank\b|aerospace\b|healthcare\b|telecom\b|financial\b|electronics\b|automotive\b|'
    r'company\b|organization\b|client\b|employer\b)',
    re.IGNORECASE,
)
_GENERIC_EMPLOYER_PLACEHOLDER_RE = re.compile(
    r'^\s*\[?(?:company|organization|client|employer)\s+name(?:\s+here)?\]?\s*$|'
    r'^\s*\[?(?:confidential|undisclosed)\s+(?:company|employer|client|organization)\]?\s*$',
    re.IGNORECASE,
)
_LOCATION_REGION_OR_COUNTRY = (
    r'(?:[A-Z]{2}|state|country|remote|'
    r'india|usa|u\.s\.a\.?|us|u\.s\.|united\s+states|uk|u\.k\.|united\s+kingdom|'
    r'canada|australia|singapore|germany|france|netherlands|ireland|uae|u\.a\.e\.|united\s+arab\s+emirates|'
    r'japan|switzerland|sweden|new\s+zealand|israel|malaysia|philippines|indonesia|'
    r'andhra\s+pradesh|arunachal\s+pradesh|assam|bihar|chhattisgarh|goa|gujarat|haryana|'
    r'himachal\s+pradesh|jharkhand|karnataka|kerala|madhya\s+pradesh|maharashtra|manipur|'
    r'meghalaya|mizoram|nagaland|odisha|punjab|rajasthan|sikkim|tamil\s+nadu|telangana|'
    r'tripura|uttar\s+pradesh|uttarakhand|west\s+bengal|delhi|new\s+delhi|ncr|chandigarh|'
    r'puducherry|jammu\s+and\s+kashmir|ladakh)'
)
_LOCATION_LINE_RE = re.compile(
    rf'^(?:'
    rf'remote|'
    rf'[A-Za-z][A-Za-z .-]*?(?:\s*,\s*[A-Za-z][A-Za-z .-]*?)?\s*(?:,|\|)\s*{_LOCATION_REGION_OR_COUNTRY}(?:\s+\d{{5,6}}(?:-\d{{4}})?)?'
    rf')$',
    re.IGNORECASE,
)
_MONTH_NAME_PATTERN = (
    r'(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|'
    r'sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)'
)
_CALENDAR_DATE_RANGE_RE = re.compile(
    r'\b(?:'
    r'(?:(?:\d{1,2}[./-]|' + _MONTH_NAME_PATTERN + r'\.?,?\s+)?(?:19\d{2}|20[0-3]\d))\s*(?:-|–|—|to|\s+until\s+|\s+till\s+)\s*'
    r'(?:(?:\d{1,2}[./-]|' + _MONTH_NAME_PATTERN + r'\.?,?\s+)?(?:19\d{2}|20[0-3]\d)|present|ongoing|current(?:ly)?|till\s+date|to\s+date|now|\d{2})'
    r')\b',
    re.IGNORECASE,
)
_EMPLOYMENT_DURATION_RE = re.compile(
    r'\b(?:'
    r'(?:(?:\d{1,2}[./-]|' + _MONTH_NAME_PATTERN + r'\.?,?\s+)?(?:19\d{2}|20[0-3]\d))\s*(?:-|–|—|to|\s+until\s+|\s+till\s+)\s*'
    r'(?:(?:\d{1,2}[./-]|' + _MONTH_NAME_PATTERN + r'\.?,?\s+)?(?:19\d{2}|20[0-3]\d)|present|ongoing|current(?:ly)?|till\s+date|to\s+date|now|\d{2})|'
    r'\d+\s+(?:months?|yrs?|years?)'
    r')\b',
    re.IGNORECASE,
)
_PURE_DATE_TOKEN_RE = re.compile(
    r'^(?:' + _MONTH_NAME_PATTERN + r'\.?|19\d{2}|20[0-3]\d|\d{1,2}|present|current(?:ly)?|ongoing|now|till|until|to|[-–—/.,\s])+$',
    re.IGNORECASE,
)
_TENURE_PHRASE_RE = re.compile(
    r'\b(?:\d+\+?\s+(?:months?|yrs?|years?)\s+of\b|'
    r'(?:over|with|have|\+|>)\s+\d+\+?\s+(?:months?|yrs?|years?)\b|'
    r'\b\d+\+?\s+(?:months?|yrs?|years?)\s+(?:experience|in\b))',
    re.IGNORECASE,
)
_TRAILING_JUNCTION_RE = re.compile(r'\b(?:and|or|with|of|in|at|for|to|including|as|the|an|a|by)\s*$', re.IGNORECASE)
_LEADING_JUNCTION_RE = re.compile(r'^(?:and|or|with|of|including|as)\b', re.IGNORECASE)
_COMPOUND_SKILL_HEADING_RE = re.compile(
    r'^(?:(?:core|key|technical|professional|major|primary|areas?\s+of)\s+)?'
    r'(?:skills?|competenc(?:y|ies)|proficienc(?:y|ies)|expertise|technolog(?:y|ies)|tech\s*stack|tools?|qualifications?|skill\s*set)'
    r'(?:\s*(?:&|and|/|\+)\s*(?:(?:core|key|technical|professional|major|primary|areas?\s+of)\s+)?'
    r'(?:skills?|competenc(?:y|ies)|proficienc(?:y|ies)|expertise|technolog(?:y|ies)|tech\s*stack|tools?|qualifications?|skill\s*set))+$',
    re.IGNORECASE,
)
_RESPONSIBILITY_ACTION_START_RE = re.compile(
    r'^(?:developed|built|created|implemented|designed|trained|evaluated|achieved|improved|'
    r'reduced|increased|integrated|deployed|engineered|architected|used|utilized|applied|'
    r'managed|led|directed|oversaw|supervised|coordinated|spearheaded|maintained|supported|'
    r'assisted|collaborated|conducted|facilitated|monitored|executed|delivered|optimized|'
    r'authored|provided|responsible\s+for|handled|analyzed|tested|researched|configured|documented|'
    r'administered|programmed|automated|established|operated)\b',
    re.IGNORECASE,
)
_SKILL_CATEGORY_PREFIX_RE = re.compile(
    r'^(?!https?://)[A-Za-z][A-Za-z0-9 &/+._-]{0,40}\s*:\s*',
)
_SKILL_CATEGORY_NOUN = (
    r'(?:backend|frontend|tools|cloud|frameworks|libraries|databases|storage|'
    r'devops|ai|data|productivity|strategy|research|technical|languages|'
    r'analytics|product|design|testing|qa|security|platforms|skills|competencies)'
)
_COLONLESS_SKILL_CATEGORY_LABELS = (
    rf'(?:'
    rf'{_SKILL_CATEGORY_NOUN}\s*&\s*{_SKILL_CATEGORY_NOUN}|'
    r'programming\s+languages'
    r')'
)
_COLONLESS_SKILL_CATEGORY_PREFIX_RE = re.compile(
    rf'^{_COLONLESS_SKILL_CATEGORY_LABELS}\s+',
    re.IGNORECASE,
)
_STANDALONE_SKILL_CATEGORY_HEADER_RE = re.compile(
    rf'^(?:{_COLONLESS_SKILL_CATEGORY_LABELS}|data)\s*$',
    re.IGNORECASE,
)
_EMBEDDED_SKILL_CATEGORY_RE = re.compile(
    rf'\s+{_COLONLESS_SKILL_CATEGORY_LABELS}\s+',
    re.IGNORECASE,
)
_PAREN_TECH_GROUP_RE = re.compile(
    r'^(?:vector\s+databases|databases|frameworks|tools|libraries|languages|cloud)\s*\(([^()]+)\)$',
    re.IGNORECASE,
)
_NON_TECH_CATEGORY_RE = re.compile(
    r'^(?:(?:soft|interpersonal|personal|behavioral|non[\s-]*technical|spoken|academic|education|honors?|awards?|hobbies|interests?|extra[\s-]*curricular|responsibilit(?:y|ies)|tasks?|operations?|duties)\b[A-Za-z0-9\s&/,-]{0,50})\s*:\s*',
    re.IGNORECASE,
)
_SPOKEN_LANGUAGE_CATEGORY_RE = re.compile(
    r'^languages?\s*:\s*(?:.*\b(?:english|hindi|spanish|french|german|telugu|tamil|kannada|marathi|bengali|fluent|native|conversational)\b.*)$',
    re.IGNORECASE,
)
_ACADEMIC_SCORE_OR_GRADE_RE = re.compile(
    r'(?:\b(?:cgpa|sgpa|gpa|marks?|percentage|percentile|rank|grade)\b|'
    r'\b\d+(?:\.\d+)?\s*%|'
    r'\b\d+(?:\.\d+)?\s*/\s*(?:10|100|4(?:\.0)?))',
    re.IGNORECASE,
)
_INSTITUTION_RE = re.compile(
    r'\b(?:university|college|institute|school|academy|polytechnic|campus|memorial)\b',
    re.IGNORECASE,
)
_SOFT_SKILL_RE = re.compile(
    r'\b(?:communication|interpersonal|teamwork|team\s+player|leadership|problem\s+solving|'
    r'critical\s+thinking|adapt(?:ab(?:le|ility)|ive|ing)?|work\s+ethic|positive\s+attitude|'
    r'quick\s+learner|self[\s-]motivated|hard\s*working|multitasking|public\s+speaking|'
    r'collaboration|decision\s+making|conflict\s+resolution)\b',
    re.IGNORECASE,
)
_SPOKEN_LANGUAGE_RE = re.compile(
    r'^(?:english|hindi|spanish|french|german|mandarin|chinese|japanese|telugu|tamil|kannada|marathi|bengali|gujarati|urdu|arabic|russian|italian)$',
    re.IGNORECASE,
)
_STANDALONE_JOB_TITLE_RE = re.compile(
    r'^(?:(?:senior|sr\.?|junior|jr\.?|lead|principal|staff|chief|associate|assistant|asst\.?|head|managing|entry[\s-]level)\s+)?'
    r'(?:[A-Za-z0-9_+-]+\s+)*'
    r'(?:architect|administrator|manager|director|supervisor|coordinator|specialist|consultant|recruiter|accountant|auditor|officer|instructor|representative|liaison|executive|technician|developer|programmer|engineer)'
    r'(?:\s+(?:lead|manager|director|coordinator|specialist|consultant|architect|administrator))?$',
    re.IGNORECASE,
)
_ORG_ENTITY_RE = re.compile(
    r'^(?:client|clients|company|companies|employer|employers|organization|organizations|customer|customers|vendor|vendors|stakeholder|stakeholders)$',
    re.IGNORECASE,
)
_WORKPLACE_DUTY_OR_ACTION_RE = re.compile(
    r'^(?:support|supporting|supported|maintenance|maintain|maintains|maintaining|'
    r'inspect|inspects|inspecting|inspected|inspection|inspections|pick|picking|packing|pack|'
    r'ship|shipping|shipped|shipment|shipments|receiving|receive|receives|handling|handle|handles|'
    r'operating|operate|operates|operation|operations|troubleshoot|troubleshooting|troubleshoots|'
    r'coordinate|coordinating|coordinates|coordination|monitoring|monitor|monitors|'
    r'assisting|assist|assists|delivery|delivering|delivers|tracking|track|tracks|'
    r'documenting|documentation|document|documents|reporting|report|reports|'
    r'scheduling|schedule|schedules|billing|purchasing|procurement)$',
    re.IGNORECASE,
)
_DUTY_ACTION_CLAUSE_RE = re.compile(
    r'^(?:'
    r'responsible\s+for|managed|managing|supervising|supervised|inspecting|inspected|'
    r'operating|operated|handling|handled|shipping|shipped|delivering|delivered|'
    r'assisting|assisted|coordinating|coordinated|maintaining|maintained|supporting|supported|'
    r'scheduling|scheduled|troubleshooting|troubleshot'
    r')\b',
    re.IGNORECASE,
)
_ALL_SECTION_HEADERS_LOWER: set[str] = {
    alias.lower()
    for aliases in _SECTION_ALIASES.values()
    for alias in aliases
}
_DUTY_CLAUSE_PREP_RE = re.compile(
    r'\b(?:across|according\s+to|in\s+accordance\s+with|on\s+a\s+(?:daily|weekly|regular)\s+basis|for\s+(?:client|customer)\s+support)\b',
    re.IGNORECASE,
)
# Company/employer description lines are context, not candidate responsibility evidence.
# First-person contributions (I/We/They/...) are explicitly excluded from this pattern.
_COMPANY_DESCRIPTION_EVIDENCE_RE = re.compile(
    r'^(?!(?:I|We|They|This|That|These|There|Here|It|He|She)\b)'
    r'[A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*)*\s+'
    r'(?:builds?|develops?|provides?|offers?|specializes?|focuses?|operates?|delivers?|'
    r'creates?|designs?|supplies?|serves?)\b'
)
_GENERIC_COMPANY_DESCRIPTION_EVIDENCE_RE = re.compile(
    r'^(?:the\s+)?(?:company|employer|organization|organisation|firm|business|enterprise|'
    r'startup|vendor|client|group|corporation)\s+'
    r'(?:builds?|develops?|provides?|offers?|specializes?|focuses?|operates?|delivers?|'
    r'creates?|designs?|supplies?|serves?)\b',
    re.IGNORECASE,
)
_GENERIC_NON_SKILL_WORDS_RE = re.compile(
    r'^(?:'
    r'concept|concepts|feature|features|policy|policies|process|processes|procedure|procedures|'
    r'guideline|guidelines|standard|standards|specification|specifications|requirement|requirements|'
    r'task|tasks|duty|duties|activity|activities|workflow|workflows|'
    r'programming|coding|server|servers|switch|switches|network|networks|networking|'
    r'backup|backups|mechanical|electrical|electronic|video|audio|media|'
    r'virtual\s+man?chines?|virtual\s+systems?|'
    r'hardware|software|firmware|infrastructure|methodology|methodologies|'
    r'development|management|team|'
    r'overview|summary|introduction|background|experience|work|employment|'
    r'project|projects|application|applications|repo|repository|'
    r'daily|weekly|monthly|annual|routine|regular|system|systems|item|items|part|parts|order|orders'
    r')$',
    re.IGNORECASE,
)
_PROJECT_TECH_LINE_RE = re.compile(
    r'^(?:tech(?:nologies(?:\s+used)?|\s*stack)?|tools?(?:\s*used)?|built\s+with|stack)\s*:\s*(.+)$',
    re.IGNORECASE,
)
_PROJECT_MODEL_OR_ALGO_LINE_RE = re.compile(
    r'^(?:models?(?:\s*used)?|algorithms?)\s*:\s*(.+)$',
    re.IGNORECASE,
)
_PROJECT_META_LINE_RE = re.compile(
    r'^(?:tech(?:nologies(?:\s+used)?|\s*stack)?|tools?(?:\s*used)?|built\s+with|stack|'
    r'models?(?:\s*used)?|algorithms?|frameworks?|'
    r'github(?:\s+repo(?:sitory)?|\s+link)?|git|repo(?:sitory)?(?:\s+link)?|source\s+code|'
    r'(?:live\s+)?demo|link|url|domain|duration|(?:project\s+)?period|timeline|dates?|role|team\s*size)\s*:\s*(.*)$',
    re.IGNORECASE,
)
_PROJECT_META_HEADING_ONLY_RE = re.compile(
    r'^(?:tech(?:nologies(?:\s+used)?|\s*stack)?|tools?(?:\s*used)?|built\s+with|stack|'
    r'models?(?:\s+used)?|algorithms?|frameworks?|'
    r'github(?:\s+repo(?:sitory)?|\s+link)?|git|repo(?:sitory)?(?:\s+link)?|source\s+code|'
    r'(?:live\s+)?demo|link|url|domain|duration|(?:project\s+)?period|timeline|dates?|role|team\s*size)\s*:?\s*$',
    re.IGNORECASE,
)
_PROJECT_NUMBERED_HEADING_RE = re.compile(r'^\d+[.)]\s+(.+)$')
_PROJECT_ACTION_START_RE = re.compile(
    r'^(?:developed|built|created|implemented|designed|trained|evaluated|achieved|improved|'
    r'reduced|increased|integrated|deployed|engineered|architected|used|utilized|applied)\b',
    re.IGNORECASE,
)
# Prose description starters that should never be merged onto a preceding project title.
_PROSE_SENTENCE_START_RE = re.compile(
    r'^(?:'
    r'(?:I|We|They|This|That|These|There|Here)\b'
    r'|It(?:\s+[a-z]+)?\s+(?:is|are|was|were|has|have|had|will|would|can|could|should|provides?|allows?|enables?|aims?|offers?|includes?|features?|supports?|focuses?|implements?|helps?|consists?|served?|serves?)\b'
    r'|(?:The|A|An)\s+[A-Za-z]+\s+(?:is|are|was|were|has|have|had|utilizes?|uses?|provides?|allows?|enables?|aims?|offers?|includes?|features?|supports?|focuses?|implements?|helps?)\b'
    r')',
    re.IGNORECASE,
)
_SUPERVISOR_OR_CONTACT_METADATA_RE = re.compile(
    r'\b(?:supervisors?|contact|references?)\s*:\s*[A-Za-z]|'
    r'\b(?:may\s+be\s+contacted|contact\s*:\s*(?:yes|no))\b',
    re.IGNORECASE,
)
_GENERIC_SECTION_WORDS = {
    'working', 'experience', 'work', 'employment', 'career', 'history',
    'duties', 'responsibilities', 'responsibility', 'overview', 'summary',
    'projects', 'skills', 'education', 'internship', 'internships',
}
_RESULT_HINT_RE = re.compile(
    r'(?:\b(?:achiev(?:ed|ing)|improv(?:ed|ement|ing)|reduc(?:ed|ing|tion)|increas(?:ed|ing|e)|'
    r'boost(?:ed|ing)|outperform(?:ed|ing)|accuracy|precision|recall|f1(?:-score)?|psnr|ssim|'
    r'bleu|rouge|latency|throughput|speedup|results?|outcome|impact)\b'
    r'|\b\d+(?:\.\d+)?%\s*(?:improvement|accuracy|reduction|increase|faster|higher|lower|better|clearer|gain|boost|clarity|quality)\b'
    r'|\b(?:by|with)\s+(?:~|approx\.?|approximately|about|around|nearly|over|up\s+to)?\s*\d+(?:\.\d+)?%'
    r'|\b\d+(?:\.\d+)?x\s*(?:faster|speedup|improvement|throughput|higher|better)\b)',
    re.IGNORECASE,
)
_QUANTITATIVE_DETAIL_RE = re.compile(
    r'\b\d[\d,]*\+\s+[A-Za-z][A-Za-z0-9/+_-]*'
    r'(?:\s+(?!with\b|using\b|for\b|and\b|or\b|in\b|on\b|to\b|of\b|over\b|across\b|from\b|by\b|'
    r'while\b|when\b|where\b|that\b|which\b|as\b|who\b|after\b|before\b)[A-Za-z][A-Za-z0-9/+_-]*){0,2}'
    r'|\b\d[\d,]*\s+(?:image\s+samples?|images?|samples?|documents?(?:/text\s+samples?)?|'
    r'responsive\s+pages?|pages?|rest\s+apis?|apis?|endpoints?|microservices?|models?|'
    r'datasets?|users?|records?|rows?|tables?|modules?|components?|features?)\b',
    re.IGNORECASE,
)
_QUANTITATIVE_METRIC_EVIDENCE_RE = re.compile(
    r'(?:'
    r'\b\d+(?:\.\d+)?\s*%'
    r'|\b\d+(?:\.\d+)?\s*x\b'
    r'|\b\d+(?:\.\d+)?\s*(?:ms|s|sec|secs|seconds?|min|mins|minutes?|hrs?|hours?|days?|db|fps|gb|mb|kb|rps|qps|tps|tokens?/s)\b'
    r'|\b(?:accuracy|precision|recall|f1(?:-score)?|psnr|ssim|bleu|rouge|latency|throughput|speedup|score|auc|rmse|mae|mse)\b[^.!?\n]{0,20}\b\d+(?:\.\d+)?'
    r'|\b\d+(?:\.\d+)?[^.!?\n]{0,20}\b(?:accuracy|precision|recall|f1(?:-score)?|psnr|ssim|bleu|rouge|latency|throughput|speedup|score|auc|rmse|mae|mse|improvement|reduction|increase|faster|higher|lower|better|clearer|gain|boost)\b'
    r'|\b(?:by|from|to|under|below|above|over|within|up\s+to|approx\.?|approximately)\s+~?\d+(?:\.\d+)?\b'
    r')',
    re.IGNORECASE,
)
_PROJECT_URL_RE = re.compile(r'https?://\S+|(?:www\.)?github\.com/\S*', re.IGNORECASE)
_DOMAIN_LABEL_RE = re.compile(
    r'^(?:'
    r'(?:deep\s+learning|machine\s+learning|generative\s+ai|artificial\s+intelligence|ai\s*/\s*ml|'
    r'computer\s+vision|nlp|natural\s+language\s+processing|data\s+science|'
    r'full[\s-]*stack(?:\s+web)?\s+development|web\s+development|frontend\s+development|'
    r'backend\s+development|mobile\s+development|cloud\s+computing|devops|'
    r'multi[\s-]*agent\s+systems|speech\s+processing)'
    r'(?:\s*(?:/|&)\s*(?:deep\s+learning|machine\s+learning|generative\s+ai|artificial\s+intelligence|'
    r'computer\s+vision|nlp|natural\s+language\s+processing|data\s+science|web\s+development|'
    r'full[\s-]*stack(?:\s+web)?\s+development))?'
    r'|github(?:\s+link)?|live\s+demo|demo'
    r')$',
    re.IGNORECASE,
)
# Domain/category label core phrases used for standalone, trailing, and compound badge stripping.
_DOMAIN_LABEL_CORE = (
    r'(?:deep\s+learning|machine\s+learning|generative\s+ai|artificial\s+intelligence|ai\s*/\s*ml|'
    r'computer\s+vision|nlp|natural\s+language\s+processing|data\s+science|'
    r'full[\s-]*stack(?:\s+web)?\s+development|web\s+development|frontend\s+development|'
    r'backend\s+development|mobile\s+development|cloud\s+computing|devops|'
    r'multi[\s-]*agent\s+systems|speech\s+processing)'
)
_TRAILING_DOMAIN_LABEL_RE = re.compile(
    r'\s+(?P<label>' + _DOMAIN_LABEL_CORE
    + r'(?:\s*(?:/|&)\s*' + _DOMAIN_LABEL_CORE + r')?)'
    + r'\s*$',
    re.IGNORECASE,
)
_COMPOUND_DOMAIN_LABEL_RE = re.compile(
    r'(?:^|\s)' + _DOMAIN_LABEL_CORE + r'\s*(?:/|&)\s*' + _DOMAIN_LABEL_CORE + r'(?=\s|$)',
    re.IGNORECASE,
)
_PREPOSITION_TAIL_RE = re.compile(
    r'\b(?:using|with|for|in|on|of|to|via|by|from|and|or|the|a|an)$',
    re.IGNORECASE,
)
_CONTINUATION_TAIL_RE = re.compile(
    r'(?:[,;(\-–—]|\b(?:and|or|with|using|for|of|in|to|on|from|across|via|by|the|a|an))$',
    re.IGNORECASE,
)
_CLASSICAL_ML_ALGORITHMS: set[str] = {
    'Decision Tree', 'Random Forest', 'Logistic Regression', 'Linear Regression',
    'SVM', 'K-Means', 'Gradient Boosting',
}
_MODEL_OR_ALGORITHM_SKILLS: set[str] = {
    'SRCNN', 'CNN', 'RNN', 'LSTM', 'GAN', 'ResNet', 'YOLO',
    'T5', 'BERT', 'RoBERTa', 'GPT', 'LLaMA', 'LLM',
    'Transformer models', 'Transformers', 'XGBoost', 'LightGBM',
} | _CLASSICAL_ML_ALGORITHMS

# Canonical technical skills for extracting explicit technologies from the Projects section.
_KNOWN_TECH_SKILLS: tuple[str, ...] = (
    'Python', 'Java', 'JavaScript', 'JS', 'TypeScript', 'C++', 'C#', 'C', 'Go', 'Golang', 'Rust',
    'Ruby', 'Ruby on Rails', 'PHP', 'Swift', 'Kotlin', 'Scala', 'R', 'SQL', 'HTML5', 'HTML', 'CSS3', 'CSS', 'Sass',
    'React', 'React.js', 'ReactJS', 'Next.js', 'NextJS', 'Angular', 'Vue', 'Vue.js', 'VueJS',
    'Svelte', 'Redux', 'Tailwind CSS', 'Bootstrap', 'jQuery', 'Vite', 'Webpack', 'Material UI',
    'Node.js', 'NodeJS', 'Express.js', 'Express JS', 'Express',
    'FastAPI', 'Django', 'Flask', 'Spring Boot', 'Spring', '.NET', 'ASP.NET',
    'PostgreSQL', 'MySQL', 'SQLite', 'MongoDB', 'Redis', 'Elasticsearch', 'Firebase', 'Supabase',
    'DynamoDB', 'Oracle', 'Cassandra', 'Prisma', 'Mongoose',
    'Docker', 'Kubernetes', 'AWS', 'Azure', 'GCP', 'Terraform', 'Jenkins', 'GitHub Actions',
    'Git', 'Linux', 'Nginx', 'GraphQL', 'REST', 'gRPC', 'Kafka', 'RabbitMQ', 'Celery',
    'JWT', 'OAuth', 'WebSockets', 'Socket.IO',
    'TensorFlow', 'PyTorch', 'Keras', 'Scikit-learn', 'Pandas', 'NumPy', 'SciPy',
    'Matplotlib', 'Seaborn', 'OpenCV', 'XGBoost', 'LightGBM',
    'Decision Tree', 'Random Forest', 'Logistic Regression', 'Linear Regression',
    'SVM', 'K-Means', 'Gradient Boosting',
    'SRCNN', 'CNN', 'RNN', 'LSTM', 'GAN', 'ResNet', 'YOLO',
    'T5', 'BERT', 'RoBERTa', 'GPT', 'LLaMA', 'LLM',
    'Transformer models', 'Transformers', 'Hugging Face', 'LangChain',
    'Natural Language Processing', 'NLP', 'Information retrieval',
    'Computer Vision', 'Machine Learning', 'Deep Learning', 'Artificial Intelligence', 'RAG',
    'NLTK', 'spaCy', 'FAISS', 'ChromaDB', 'Pinecone',
    'Power BI', 'Tableau', 'MS Excel', 'Excel', 'Claude', 'ChatGPT',
    'Spark', 'Hadoop', 'Airflow', 'Jest', 'Pytest', 'Selenium', 'Playwright',
)

_SKILL_ALIASES: dict[str, str] = {
    'express': 'Express.js',
    'express js': 'Express.js',
    'express.js': 'Express.js',
    'expressjs': 'Express.js',
    'node': 'Node.js',
    'node js': 'Node.js',
    'node.js': 'Node.js',
    'nodejs': 'Node.js',
    'react': 'React',
    'react.js': 'React',
    'reactjs': 'React',
    'next.js': 'Next.js',
    'nextjs': 'Next.js',
    'vue.js': 'Vue.js',
    'vuejs': 'Vue.js',
    'js': 'JavaScript',
    'javascript': 'JavaScript',
    'ts': 'TypeScript',
    'typescript': 'TypeScript',
    'html': 'HTML',
    'html5': 'HTML5',
    'css': 'CSS',
    'css3': 'CSS3',
    'nlp': 'Natural Language Processing (NLP)',
    'natural language processing': 'Natural Language Processing (NLP)',
    'natural language processing (nlp)': 'Natural Language Processing (NLP)',
    'oops': 'OOP',
    'oop': 'OOP',
    'object oriented programming': 'OOP',
    'object-oriented programming': 'OOP',
    'information retrieval': 'Information retrieval',
    'transformer models': 'Transformer models',
    'pytorch': 'PyTorch',
    'tensorflow': 'TensorFlow',
    'numpy': 'NumPy',
    'pandas': 'Pandas',
    'scikit-learn': 'Scikit-learn',
    'sklearn': 'Scikit-learn',
    'fastapi': 'FastAPI',
    'ruby on rails': 'Ruby on Rails',
    'rails': 'Ruby on Rails',
    'rest': 'REST',
    'rest api': 'REST',
    'rest apis': 'REST',
    'restful api': 'REST',
    'restful apis': 'REST',
    'restful': 'REST',
    'sql': 'SQL',
    'mysql': 'MySQL',
    'postgresql': 'PostgreSQL',
    'postgres': 'PostgreSQL',
    'mongodb': 'MongoDB',
    'sqlite': 'SQLite',
    'kubernetes': 'Kubernetes',
    'k8s': 'Kubernetes',
    'srcnn': 'SRCNN',
    'cnn': 'CNN',
    't5': 'T5',
    'bert': 'BERT',
    'tailwind css': 'Tailwind CSS',
    'tailwindcss': 'Tailwind CSS',
    'github actions': 'GitHub Actions',
    'power bi': 'Power BI',
    'powerbi': 'Power BI',
}

_TECH_SKILLS_LOWER: set[str] = {s.lower() for s in _KNOWN_TECH_SKILLS} | {s.lower() for s in _SKILL_ALIASES} | {
    'c', 'r', 'sql', 'html', 'css', 'js', 'ts', 'aws', 'gcp', 'azure', 'git', 'api', 'rest', 'graphql', 'ci/cd'
}


def _is_skill_list(parts: list[str]) -> bool:
    """Check if all or primary parts in a delimited line are technical skills or domain badges."""
    cleaned_parts = [p.strip() for p in parts if isinstance(p, str) and p.strip()]
    if not cleaned_parts:
        return False
    matching_skills = sum(
        1 for p in cleaned_parts if p.lower() in _TECH_SKILLS_LOWER or _DOMAIN_LABEL_RE.match(p)
    )
    if matching_skills == len(cleaned_parts):
        return True
    if (
        len(cleaned_parts) >= 2
        and matching_skills >= 2
        and matching_skills * 2 >= len(cleaned_parts)
        and all(len(p.split()) <= 4 for p in cleaned_parts)
    ):
        return True
    return False


def _has_video_extension(name: str) -> bool:
    lower = name.lower()
    return any(lower.endswith(ext) for ext in _VIDEO_EXTENSIONS)


def _has_image_extension(name: str) -> bool:
    lower = name.lower()
    return any(lower.endswith(ext) for ext in _IMAGE_EXTENSIONS)


def _inspect_pdf_media(reader) -> None:
    """Validate PDF embedded media: reject embedded videos and >1 embedded image."""
    image_count = 0
    for page in reader.pages:
        annots = page.get('/Annots') or []
        if hasattr(annots, 'get_object'):
            annots = annots.get_object()
        for annot_ref in annots:
            annot = annot_ref.get_object() if hasattr(annot_ref, 'get_object') else annot_ref
            subtype = str(annot.get('/Subtype', ''))
            if subtype in {'/Movie', '/RichMedia', '/Screen'}:
                raise ValueError('Resumes containing embedded video content are not allowed')
        image_count += len(page.images)

    # Also check PDF EmbeddedFiles name tree for embedded video files.
    root = reader.trailer.get('/Root')
    if hasattr(root, 'get_object'):
        root = root.get_object()
    if root and '/Names' in root:
        names = root['/Names']
        if hasattr(names, 'get_object'):
            names = names.get_object()
        if '/EmbeddedFiles' in names:
            ef_tree = names['/EmbeddedFiles']
            if hasattr(ef_tree, 'get_object'):
                ef_tree = ef_tree.get_object()
            ef_names = ef_tree.get('/Names') or []
            for item in ef_names:
                obj = item.get_object() if hasattr(item, 'get_object') else item
                if isinstance(obj, str) and _has_video_extension(obj):
                    raise ValueError('Resumes containing embedded video content are not allowed')
                if hasattr(obj, 'get'):
                    fname = str(obj.get('/F', '') or obj.get('/UF', ''))
                    if fname and _has_video_extension(fname):
                        raise ValueError('Resumes containing embedded video content are not allowed')

    if image_count > 1:
        raise ValueError('Resumes may contain at most 1 embedded image (profile photo)')


def _inspect_docx_media(zf: zipfile.ZipFile) -> None:
    """Validate DOCX embedded media: reject embedded videos and >1 embedded image."""
    image_count = 0
    for name in zf.namelist():
        lower = name.lower()
        if _has_video_extension(lower):
            raise ValueError('Resumes containing embedded video content are not allowed')
        if lower.startswith('word/media/') and _has_image_extension(lower):
            image_count += 1

    if '[Content_Types].xml' in zf.namelist():
        ct_xml = zf.read('[Content_Types].xml').decode('utf-8', errors='ignore').lower()
        if 'contenttype="video/' in ct_xml:
            raise ValueError('Resumes containing embedded video content are not allowed')

    for name in zf.namelist():
        lower = name.lower()
        if lower.endswith('.rels') or lower == 'word/document.xml':
            xml_text = zf.read(name).decode('utf-8', errors='ignore')
            if '<a:videoFile' in xml_text or '<w:movie' in xml_text or 'relationships/video' in xml_text:
                raise ValueError('Resumes containing embedded video content are not allowed')

    if image_count > 1:
        raise ValueError('Resumes may contain at most 1 embedded image (profile photo)')


# PDF extraction using pypdf
_TEX_METADATA_RE = re.compile(r'\b(?:tex|latex|luatex|pdftex)\b', re.IGNORECASE)
_TJ_FALSE_SPACE_MIN = 95.0
_TJ_FALSE_SPACE_MAX = 118.75


def _pdf_tounicode_map(font_obj) -> dict[int, str] | None:
    tu = font_obj.get('/ToUnicode')
    if not tu:
        return {}
    try:
        data = tu.get_object().get_data().decode('latin1')
    except Exception:
        return None
    mapping: dict[int, str] = {}
    found_any = False
    try:
        for block in re.findall(r'beginbfchar(.*?)endbfchar', data, re.S):
            if '[' in block or ']' in block:
                return None
            pairs = re.findall(r'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>', block)
            if not pairs:
                if block.strip():
                    return None
                continue
            found_any = True
            for code_hex, dst_hex in pairs:
                try:
                    code = int(code_hex, 16)
                    dst = bytes.fromhex(dst_hex).decode('utf-16-be')
                except Exception:
                    return None
                if not dst:
                    return None
                mapping[code] = dst
        for block in re.findall(r'beginbfrange(.*?)endbfrange', data, re.S):
            if '[' in block or ']' in block:
                return None
            tokens = re.findall(r'<([0-9A-Fa-f]+)>', block)
            if not tokens:
                if block.strip():
                    return None
                continue
            if len(tokens) % 3 != 0:
                return None
            found_any = True
            for i in range(0, len(tokens), 3):
                try:
                    start = int(tokens[i], 16)
                    end = int(tokens[i + 1], 16)
                    dst = bytes.fromhex(tokens[i + 2]).decode('utf-16-be')
                except Exception:
                    return None
                if not dst or start > end or end > 0x10FFFF or end - start > 0x10000:
                    return None
                base = ord(dst[0])
                for offset, code in enumerate(range(start, end + 1)):
                    try:
                        mapping[code] = chr(base + offset)
                    except Exception:
                        return None
    except Exception:
        return None
    if not found_any and data.strip():
        return None
    return mapping


def _pdf_space_code_from_mapping(mapping: dict[int, str]) -> int | None:
    for code, char in mapping.items():
        if char == ' ':
            return code
    return 32


def _pdf_space_code(font_obj) -> int | None:
    mapping = _pdf_tounicode_map(font_obj)
    if mapping is None:
        return None
    return _pdf_space_code_from_mapping(mapping)


def _pdf_type0_space_width(font_obj, space_code: int) -> float | None:
    try:
        descendants = font_obj.get('/DescendantFonts')
        if hasattr(descendants, 'get_object'):
            descendants = descendants.get_object()
        if not descendants:
            return None
        descendant = descendants[0]
        if hasattr(descendant, 'get_object'):
            descendant = descendant.get_object()
        widths = descendant.get('/W')
        if widths is None:
            return None
        if hasattr(widths, 'get_object'):
            widths = widths.get_object()
        if not isinstance(widths, list):
            return None
        width = None
        i = 0
        while i < len(widths):
            start = int(widths[i])
            if i + 1 < len(widths) and isinstance(widths[i + 1], list):
                values = widths[i + 1]
                if start <= space_code < start + len(values):
                    width = float(values[space_code - start])
                i += 2
            elif i + 2 < len(widths):
                end = int(widths[i + 1])
                value = float(widths[i + 2])
                if start <= space_code <= end:
                    width = value
                i += 3
            else:
                return None
        if width is not None:
            return width
        default_width = descendant.get('/DW')
        if default_width is not None:
            return float(default_width)
        return 0.0
    except Exception:
        return None


def _pdf_font_has_usable_space_width(font_obj) -> bool | None:
    if font_obj is None:
        return None
    mapping = _pdf_tounicode_map(font_obj)
    if mapping is None:
        return None
    space_code = _pdf_space_code_from_mapping(mapping)
    if space_code is None:
        return None
    if str(font_obj.get('/Subtype')) == '/Type0':
        width = _pdf_type0_space_width(font_obj, space_code)
        return width > 0 if width is not None else None
    widths = font_obj.get('/Widths')
    first = font_obj.get('/FirstChar')
    if not widths or first is None:
        return False
    try:
        widths = widths.get_object()
        idx = space_code - int(first)
        return 0 <= idx < len(widths) and float(widths[idx]) > 0
    except Exception:
        return None


def _decode_pdf_bytes(data: bytes, font_obj, two_byte: bool) -> str | None:
    mapping = _pdf_tounicode_map(font_obj)
    if mapping is None:
        return None
    chars: list[str] = []
    if two_byte:
        if not mapping:
            return None
        for i in range(0, len(data) - 1, 2):
            code = int.from_bytes(data[i:i + 2], 'big')
            char = mapping.get(code)
            if char is not None:
                chars.append(char)
    else:
        for code in data:
            char = mapping.get(code)
            if char is None and not mapping and 32 <= code < 127:
                char = chr(code)
            if char is not None:
                chars.append(char)
    return ''.join(chars)


def _decode_pdf_hex(hex_str: str, font_obj, two_byte: bool) -> str | None:
    try:
        data = bytes.fromhex(hex_str)
    except Exception:
        return None
    return _decode_pdf_bytes(data, font_obj, two_byte)


def _pdf_page_content_bytes(page) -> bytes:
    contents = page.get('/Contents')
    if contents is None:
        return b''
    obj = contents.get_object() if hasattr(contents, 'get_object') else contents
    if isinstance(obj, list):
        parts = []
        for item in obj:
            item = item.get_object() if hasattr(item, 'get_object') else item
            if hasattr(item, 'get_data'):
                parts.append(item.get_data())
        return b''.join(parts)
    if hasattr(obj, 'get_data'):
        return obj.get_data()
    return b''


def _pdf_page_has_form_xobject(page) -> bool:
    try:
        resources = page.get('/Resources')
        if hasattr(resources, 'get_object'):
            resources = resources.get_object()
        xobjects = resources.get('/XObject') if resources else None
        if hasattr(xobjects, 'get_object'):
            xobjects = xobjects.get_object()
        if not xobjects:
            return False
        for ref in xobjects.values():
            obj = ref.get_object() if hasattr(ref, 'get_object') else ref
            if str(obj.get('/Subtype')) == '/Form':
                return True
        return False
    except Exception:
        return True


def _pdf_page_tj_evidence(page, page_index: int) -> tuple[dict[tuple[int, str], int], dict[tuple[int, str], int]]:
    try:
        if _pdf_page_has_form_xobject(page):
            return {}, {('*', '*'): 1}

        resources = page.get('/Resources')
        if hasattr(resources, 'get_object'):
            resources = resources.get_object()
        font_dict = resources.get('/Font') if resources else None
        if hasattr(font_dict, 'get_object'):
            font_dict = font_dict.get_object()
        if not font_dict:
            return {}, {}

        fonts = {}
        for name, ref in font_dict.items():
            obj = ref.get_object() if hasattr(ref, 'get_object') else ref
            fonts[str(name)] = obj

        data = _pdf_page_content_bytes(page).decode('latin1', errors='ignore')
        pattern = re.compile(
            r'/(F\d+)\s+[-\d.]+\s+Tf'
            r'|([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+Tm'
            r'|([-\d.]+)\s+([-\d.]+)\s+Td'
            r'|\[(.*?)\]\s*TJ',
            re.S,
        )
        token_pattern = re.compile(r'<([0-9A-Fa-f]+)>|(-?\d+(?:\.\d+)?)|\((.*?)\)', re.S)

        suspicious: dict[tuple[int, str], int] = {}
        ambiguous: dict[tuple[int, str], int] = {}
        active_font = None
        prev_char = ''

        for match in pattern.finditer(data):
            if match.group(1):
                active_font = '/' + match.group(1)
                prev_char = ''
                continue
            if match.group(7) is not None:
                prev_char = ''
                continue
            if match.group(9) is not None:
                prev_char = ''
                continue
            if active_font not in fonts:
                continue
            font_obj = fonts[active_font]
            two_byte = str(font_obj.get('/Subtype')) == '/Type0'
            tokens = []
            reliable = True
            for token_match in token_pattern.finditer(match.group(10)):
                if token_match.group(1) is not None:
                    value = _decode_pdf_hex(token_match.group(1), font_obj, two_byte)
                elif token_match.group(3) is not None:
                    try:
                        literal = token_match.group(3).encode('latin1')
                    except Exception:
                        literal = b''
                    value = _decode_pdf_bytes(literal, font_obj, two_byte)
                else:
                    tokens.append(('num', token_match.group(2)))
                    continue
                if value is None:
                    reliable = False
                    break
                tokens.append(('text', value))
            key = (page_index, active_font)
            if not reliable:
                ambiguous[key] = ambiguous.get(key, 0) + 1
                continue
            prev_char = ''
            for idx, (kind, value) in enumerate(tokens):
                if kind == 'text':
                    for char in value:
                        prev_char = char
                    continue
                try:
                    adjustment = float(value)
                except Exception:
                    continue
                if not (_TJ_FALSE_SPACE_MIN <= adjustment < _TJ_FALSE_SPACE_MAX):
                    continue
                next_char = ''
                for later_kind, later_value in tokens[idx + 1:]:
                    if later_kind == 'text' and later_value:
                        next_char = later_value[0]
                        break
                between_alnum = (
                    prev_char.isalnum() and next_char.isalnum()
                    and prev_char != ' ' and next_char != ' '
                )
                if between_alnum:
                    suspicious[key] = suspicious.get(key, 0) + 1
                else:
                    ambiguous[key] = ambiguous.get(key, 0) + 1
        return suspicious, ambiguous
    except Exception:
        return {}, {('*', '*'): 1}


def _choose_pdf_space_width(reader) -> float:
    metadata = reader.metadata or {}
    producer = str(metadata.get('/Producer') or '')
    creator = str(metadata.get('/Creator') or '')
    if not (_TEX_METADATA_RE.search(producer) or _TEX_METADATA_RE.search(creator)):
        return 200

    suspicious: dict[tuple[int, str], int] = {}
    ambiguous: dict[tuple[int, str], int] = {}
    font_objects: dict[tuple[int, str], object] = {}
    for page_index, page in enumerate(reader.pages):
        page_suspicious, page_ambiguous = _pdf_page_tj_evidence(page, page_index)
        for key, count in page_suspicious.items():
            suspicious[key] = suspicious.get(key, 0) + count
        for key, count in page_ambiguous.items():
            ambiguous[key] = ambiguous.get(key, 0) + count
        resources = page.get('/Resources')
        if hasattr(resources, 'get_object'):
            resources = resources.get_object()
        font_dict = resources.get('/Font') if resources else None
        if hasattr(font_dict, 'get_object'):
            font_dict = font_dict.get_object()
        if font_dict:
            for name, ref in font_dict.items():
                font_objects[(page_index, str(name))] = (
                    ref.get_object() if hasattr(ref, 'get_object') else ref
                )

    for key in suspicious:
        if key not in font_objects:
            ambiguous[key] = ambiguous.get(key, 0) + 1

    relevant = []
    for key, count in suspicious.items():
        if count <= 0:
            continue
        try:
            usable = _pdf_font_has_usable_space_width(font_objects.get(key))
        except Exception:
            usable = None
        if usable is False:
            relevant.append(key)
        elif usable is None:
            ambiguous[key] = ambiguous.get(key, 0) + 1
    if not relevant:
        return 200
    if sum(suspicious[key] for key in relevant) < 2:
        return 200
    if any(ambiguous.get(key, 0) for key in relevant):
        return 200
    if any(count > 0 for key, count in ambiguous.items() if key not in relevant):
        return 200
    return 250


def _extract_pdf(content: bytes) -> str:
    from pypdf import PdfReader
    if not content.lstrip().startswith(b'%PDF'):
        raise ValueError('File is not a valid PDF')
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise ValueError('Encrypted PDF files are not supported')
        _inspect_pdf_media(reader)
        try:
            space_width = _choose_pdf_space_width(reader)
        except Exception:
            space_width = 200
        text = []
        for page in reader.pages:
            page_text = page.extract_text(space_width=space_width)
            if page_text:
                text.append(page_text)
        return "\n".join(text)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f'Failed to read PDF: {e}')


# DOCX extraction using python-docx
def _extract_docx(content: bytes) -> str:
    from docx import Document
    try:
        if not zipfile.is_zipfile(io.BytesIO(content)):
            raise ValueError('File is not a valid DOCX (not a zip)')
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            _inspect_docx_media(zf)
        doc = Document(io.BytesIO(content))
        parts = []
        for para in doc.paragraphs:
            if para.text:
                parts.append(para.text)
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text for cell in row.cells]
                parts.append('\t'.join(cells))
        return "\n".join(parts)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f'Failed to read DOCX: {e}')


# TXT extraction
def _extract_txt(content: bytes) -> str:
    if content.lstrip().startswith((b'%PDF', b'PK\x03\x04')) or b'\x00' in content:
        raise ValueError('File content does not match a valid plain text file')
    try:
        return content.decode('utf-8-sig')
    except UnicodeDecodeError as e:
        raise ValueError(f'Failed to decode TXT: {e}')


def extract_text_from_file(filename: str | None, content: bytes) -> str:
    """Detect file type, validate media, and extract text.
    Supports PDF, DOCX, TXT. Raises ValueError for unsupported, corrupted, or disallowed media files.
    """
    fname = filename or ''
    lower_name = fname.lower()
    if lower_name.endswith('.pdf'):
        return _extract_pdf(content)
    if lower_name.endswith('.docx'):
        return _extract_docx(content)
    if lower_name.endswith('.txt'):
        return _extract_txt(content)
    if content[:4] == b'%PDF':
        return _extract_pdf(content)
    if content[:2] == b'PK':
        return _extract_docx(content)
    try:
        return _extract_txt(content)
    except ValueError:
        raise ValueError('Unsupported file type – only PDF, DOCX, or TXT are allowed')


def normalize_text(text: str) -> str:
    """Normalize line endings, strip control chars and excessive whitespace,
    and collapse repeated blank lines while preserving bullets and headings.

    Retained transforms are limited to NFC composition, non-breaking-space
    folding, horizontal-whitespace collapsing and control-character removal.
    No character is rewritten or guessed: question marks, hyphens, dashes and
    replacement characters are preserved as extracted.
    """
    normalized = unicodedata.normalize('NFC', text)
    normalized = _NON_BREAKING_SPACE_RE.sub(' ', normalized)
    cleaned_input = _CONTROL_CHARS_RE.sub('', normalized)
    lines = [
        _HORIZONTAL_WS_RE.sub(' ', line).strip()
        for line in cleaned_input.splitlines()
    ]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    cleaned = []
    previous_blank = False
    for line in lines:
        if line:
            cleaned.append(line)
            previous_blank = False
        else:
            if not previous_blank:
                cleaned.append('')
            previous_blank = True
    return "\n".join(cleaned)


def validate_no_emojis(text: str) -> None:
    """Reject text containing emoji characters while preserving punctuation and resume bullets."""
    if _EMOJI_RE.search(text):
        raise ValueError('Resumes containing emoji characters are not allowed')


def _normalize_heading_candidate(candidate: str) -> str:
    """Collapse OCR-spaced letters in a heading candidate (e.g. 'E D U C A T I O N' -> 'education')."""
    head_part, sep, inline_part = candidate.partition(':')
    tokens = head_part.strip().split()
    if (
        len(tokens) >= 3
        and any(len(t) == 1 for t in tokens)
        and all(len(t) <= 2 and (t.isalpha() or t == '&') for t in tokens)
    ):
        canonical = _OCR_SPACED_HEADING_MAP.get(''.join(tokens).lower())
        if canonical:
            return f'{canonical}: {inline_part.strip()}' if sep else canonical
    if _COMPOUND_SKILL_HEADING_RE.match(head_part.strip()):
        return f'technical skills: {inline_part.strip()}' if sep else 'technical skills'
    return candidate


_INTERNAL_PROJECT_QUALIFIER_RE = re.compile(
    r'^(?:key|selected|major|relevant|recent|notable|significant|client|company|assigned|internal|highlighted|main)\s+projects?',
    re.IGNORECASE,
)


def _is_internal_experience_subsection(
    raw_line: str,
    heading_candidate: str,
    inline: str,
    remaining_lines: list[str],
    seen_major_styles: set[str],
) -> bool:
    """Distinguish internal role/employment subsections from top-level major section transitions."""
    if inline:
        return True
    if _BULLET_PREFIX_RE.match(raw_line):
        return True

    clean_line = raw_line.strip()
    has_sub_qualifier = bool(_INTERNAL_PROJECT_QUALIFIER_RE.search(heading_candidate))
    if has_sub_qualifier:
        return True

    # Check for genuine subsequent employment entry before ANY next recognized major section
    for idx, future_raw in enumerate(remaining_lines):
        fl = future_raw.strip()
        if not fl:
            continue
        clean_fl = _HEADING_PREFIX_RE.sub('', fl).strip('#*=-_ .').strip()
        fl_cand = _normalize_heading_candidate(clean_fl)
        fl_cand_no_colon = fl_cand.split(':')[0].strip().lower()

        # Stop lookahead at ANY recognized major section (skills, summary, education, etc.)
        if fl_cand_no_colon in _ALL_SECTION_HEADERS_LOWER and fl_cand_no_colon not in ('experience', 'internships'):
            break

        # Explicit employment continuation headers
        if re.match(r'^(?:responsibilities|duties|work\s+history|employment\s+history)\s*:', fl, re.IGNORECASE):
            return True

        # Check for coherent subsequent employment entry:
        # A coherent entry requires an employment header (job title or employer)
        # paired with a calendar date range on a SEPARATE line within 1-2 lines, or an explicit corporate employer
        # (A project title with dates like "Enterprise Tool for Corp (2023 - 2024)" contains the date on the same line)
        if _is_employment_header_line(fl) and not _PROJECT_META_LINE_RE.match(fl):
            fl_has_role = bool(_STANDALONE_JOB_TITLE_RE.match(fl) or _TITLE_LEVEL_PREFIX_RE.search(fl))
            fl_has_employer = bool(_CORP_SUFFIX_RE.search(fl) or _is_employer_candidate_line(fl))
            if fl_has_role or fl_has_employer:
                # Check surrounding 1-2 lines for dates or matching pair
                nearby_lines = remaining_lines[max(0, idx - 1): min(len(remaining_lines), idx + 3)]
                nearby_has_date = any(
                    _CALENDAR_DATE_RANGE_RE.search(nl.strip())
                    for j, nl in enumerate(nearby_lines)
                    if nl.strip() and nl.strip() != fl
                )
                nearby_has_pair = False
                for nl in nearby_lines:
                    nls = nl.strip()
                    if not nls or nls == fl:
                        continue
                    if fl_has_role and (_CORP_SUFFIX_RE.search(nls) or _is_employer_candidate_line(nls)):
                        nearby_has_pair = True
                    elif fl_has_employer and (_STANDALONE_JOB_TITLE_RE.match(nls) or _TITLE_LEVEL_PREFIX_RE.search(nls)):
                        nearby_has_pair = True
                if nearby_has_date and (fl_has_role or fl_has_employer or nearby_has_pair):
                    return True
                if fl_has_role and nearby_has_pair:
                    return True

    # Immediate following content check:
    # If the immediate next non-empty line is a bullet, check if it represents job duty bullets
    # vs a standalone project introduction. Standalone projects typically introduce projects with project titles,
    # tech stacks, or links, whereas internal subsections directly list bulleted action items or responsibility details.
    for next_raw in remaining_lines:
        nl = next_raw.strip()
        if not nl:
            continue
        if _BULLET_PREFIX_RE.match(nl):
            nl_unbullet = _strip_bullet_prefix(nl).strip()
            # If the bullet starts with an action verb or duty keyword, it's internal duties/highlights
            if _RESPONSIBILITY_ACTION_START_RE.match(nl_unbullet) or _PROJECT_ACTION_START_RE.match(nl_unbullet) or _DUTY_ACTION_CLAUSE_RE.match(nl_unbullet):
                return True
            # If the bullet looks like "Project Name: Description", it's internal project bulleting under current job
            if ':' in nl_unbullet and len(nl_unbullet.split(':')[0].split()) <= 5:
                return True
        break

    return False


def _parse_resume_sections_with_provenance(
    text: str,
) -> tuple[dict[str, list[str]], dict[str, list[tuple[int, str]]]]:
    """Split normalized resume text into recognized sections while recording exact global 0-indexed line numbers.

    Returns:
        (sections, provenance) where:
        - sections: dict[str, list[str]]
        - provenance: dict[str, list[tuple[int, str]]] mapping section name to [(global_line_idx, line_text), ...]
    """
    sections: dict[str, list[str]] = {'header': []}
    provenance: dict[str, list[tuple[int, str]]] = {'header': []}
    current_section = 'header'
    seen_major_styles: set[str] = set()
    all_lines = text.splitlines()

    for line_idx, raw_line in enumerate(all_lines):
        line = raw_line.strip()
        if not line:
            continue
        cleaned_candidate = _HEADING_PREFIX_RE.sub('', line).strip('#*=-_ .').strip()
        heading_candidate = _normalize_heading_candidate(cleaned_candidate)
        matched_section = None
        inline_content = None
        is_bullet = bool(_BULLET_PREFIX_RE.match(line))
        in_experience = current_section in ('experience', 'internships')

        in_projects_tech_heading = (
            current_section == 'projects'
            and (
                bool(_PROJECT_TECH_LINE_RE.match(_strip_bullet_prefix(line)))
                or (
                    bool(_PROJECT_TECH_HEADING_ONLY_RE.match(_strip_bullet_prefix(line)))
                    and (
                        'skills' in sections
                        or ('UPPERCASE' in seen_major_styles and not cleaned_candidate.isupper())
                    )
                )
            )
        )

        if not in_projects_tech_heading and not (in_experience and is_bullet):
            for section, pattern in _HEADING_PATTERNS:
                m = pattern.match(heading_candidate)
                if m:
                    inline = (m.group('inline') or '').strip()
                    # Internal role subsections inside experience (e.g. "Technologies: ...",
                    # "Key Projects: ...", "Summary: ...") do not terminate the experience section.
                    if in_experience and section in ('skills', 'projects', 'summary'):
                        remaining = all_lines[line_idx + 1:]
                        if _is_internal_experience_subsection(raw_line, heading_candidate, inline, remaining, seen_major_styles):
                            continue
                    matched_section = section
                    inline_content = inline
                    break
        if matched_section:
            current_section = matched_section
            clean_head = _HEADING_PREFIX_RE.sub('', line).strip('#*=-_ .').strip()
            if clean_head.isupper() and len(clean_head) >= 4:
                seen_major_styles.add('UPPERCASE')
            elif clean_head.istitle():
                seen_major_styles.add('TITLECASE')
            sections.setdefault(current_section, [])
            provenance.setdefault(current_section, [])
            if inline_content:
                sections[current_section].append(inline_content)
                provenance[current_section].append((line_idx, inline_content))
        else:
            sections.setdefault(current_section, []).append(line)
            provenance.setdefault(current_section, []).append((line_idx, line))

    return sections, provenance


def parse_resume_sections(text: str) -> dict[str, list[str]]:
    """Split normalized resume text into recognized resume sections."""
    sections, _ = _parse_resume_sections_with_provenance(text)
    return sections


def validate_resume_content(text: str, sections: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    """Ensure the extracted text resembles a resume with multiple sections and meaningful content."""
    parsed = sections if sections is not None else parse_resume_sections(text)
    non_empty_core = [s for s in _CORE_RESUME_SECTIONS if parsed.get(s)]
    word_count = len(re.findall(r'\b\w+\b', text))
    if len(non_empty_core) < 2 or word_count < 10:
        raise ValueError(
            'Uploaded document does not appear to be a valid resume. '
            'Please include standard resume sections such as Education, Skills, Projects, or Experience.'
        )
    return parsed


def _extract_graduation_year(sections: dict[str, list[str]]) -> tuple[int | None, bool]:
    """Extract graduation year from the Education section (returns year and pursuing flag)."""
    edu_lines = sections.get('education', [])
    if not edu_lines:
        return None, False

    relevant_lines = [
        line for line in edu_lines
        if not (_LOCAL_EDU_EXCLUDED_RE.search(line) and not _LOCAL_EDU_QUALIFICATION_RE.search(line))
    ]
    if not relevant_lines:
        return None, False

    edu_text = "\n".join(relevant_lines)
    is_pursuing = bool(_PURSUING_HINT_RE.search(edu_text))
    years: list[int] = []
    for line in relevant_lines:
        # Strip ongoing ranges like "2024 - Present" so the start year isn't mistaken for graduation year.
        cleaned_line = _ONGOING_RANGE_RE.sub('', line)
        range_matches = _YEAR_RANGE_RE.findall(cleaned_line)
        if range_matches:
            for start_year, end_year in range_matches:
                if len(end_year) == 2:
                    end_year = start_year[:2] + end_year
                years.append(int(end_year))
        else:
            for y in _YEAR_RE.findall(cleaned_line):
                years.append(int(y))

    if not years:
        return None, is_pursuing
    return max(years), is_pursuing


_LOCAL_EDU_QUALIFICATION_RE = re.compile(
    r'\b(?:'
    r'ph\.?\s*d|d\.?\s*phil|doctorate|doctoral|'
    r'm\.?\s*tech|m\.?\s*e\.?|m\.?\s*s\.?|m\.?\s*sc|m\.?\s*com|m\.?\s*a\.?|'
    r'm\.?\s*des|m\.?\s*arch|m\.?\s*pharm|m\.?\s*phil|ll\.?\s*m|mca|mba|master(?:\'s|\s+of|\s+in)?|post[\s-]?graduate|'
    r'b\.?\s*tech|b\.?\s*e\.?|b\.?\s*sc|b\.?\s*com|b\.?\s*a\.?|'
    r'b\.?\s*des|b\.?\s*arch|b\.?\s*pharm|b\.?\s*ed|b\.?\s*s\.?|ll\.?\s*b|mbbs|'
    r'bca|bba|bachelor(?:\'s|\s+of|\s+in)?|under[\s-]?graduate'
    r')\b',
    re.IGNORECASE,
)
_LOCAL_EDU_EXCLUDED_RE = re.compile(
    r'\b(?:'
    r'diploma(?:\s+in\b)?|polytechnic|associate\s+degree|'
    r'higher\s+secondary|senior\s+secondary|12th|class\s*(?:xii|12)|hsc|intermediate|junior\s+college|'
    r'mpc|bipc|cec|mec|puc|plus\s+two|'
    r'10th|class\s*(?:x|10)|ssc|sslc|matriculation|secondary\s+school|high\s+school'
    r')\b',
    re.IGNORECASE,
)
_LOCAL_EDU_MARKS_RE = re.compile(
    r'^(?:marks|cgpa|sgpa|gpa|percentage|score|grade|aggregate)\b',
    re.IGNORECASE,
)
_LOCAL_EDU_CERT_NOISE_RE = re.compile(
    r'\b(?:certified|certification|certificate|coursera|udemy|edx|nanodegree|license|bootcamp)\b',
    re.IGNORECASE,
)


def _extract_edu_year_from_line(line: str) -> tuple[int | None, str]:
    """Extract a valid graduation/expected year and year_evidence from an education line without using marks."""
    if _LOCAL_EDU_MARKS_RE.match(line.strip()):
        return None, ""
    # Strip fraction-style marks like 964/1000 or 1800/2000 before scanning years
    sanitized = re.sub(r'\b\d+\s*/\s*\d+\b', '', line)
    if _ONGOING_RANGE_RE.search(sanitized):
        m_ongoing = _ONGOING_RANGE_RE.search(sanitized)
        return None, m_ongoing.group(0).strip() if m_ongoing else ""

    range_matches = list(_YEAR_RANGE_RE.finditer(sanitized))
    if range_matches:
        m = range_matches[-1]
        start_y, end_y = m.group(1), m.group(2)
        if len(end_y) == 2:
            end_y = start_y[:2] + end_y
        year_int = int(end_y)
        if 1950 <= year_int <= 2040:
            return year_int, m.group(0).strip()

    year_matches = [m for m in _YEAR_RE.finditer(sanitized) if 1950 <= int(m.group(1)) <= 2040]
    if year_matches:
        m = year_matches[-1]
        return int(m.group(1)), m.group(0).strip()
    return None, ""


def _extract_edu_institution_from_text(text: str) -> str:
    """Extract an institution name from a line if an institution indicator is present."""
    cleaned = re.sub(r'\([^)]*\)', '', text)
    cleaned = _YEAR_RANGE_RE.sub('', cleaned)
    cleaned = _YEAR_RE.sub('', cleaned)
    for part in re.split(r'\s*[,|–—-]\s*', cleaned):
        seg = part.strip(' .:-–—')
        if not seg or _LOCAL_EDU_MARKS_RE.match(seg):
            continue
        if _INSTITUTION_RE.search(seg) and not _LOCAL_EDU_QUALIFICATION_RE.search(seg):
            return seg
    return ""


def _extract_education_records_locally(sections: dict[str, list[str]]) -> list[dict]:
    """Deterministically extract structured undergraduate+ academic records from the Education section."""
    edu_lines = sections.get('education', [])
    if not edu_lines:
        return []

    records: list[dict] = []
    seen_keys: set[tuple[str, str, int | None]] = set()
    last_was_excluded = False

    for raw in edu_lines:
        line = _strip_bullet_prefix(raw).strip()
        if not line or _LOCAL_EDU_CERT_NOISE_RE.search(line):
            continue

        has_qual = bool(_LOCAL_EDU_QUALIFICATION_RE.search(line))
        is_excluded = bool(_LOCAL_EDU_EXCLUDED_RE.search(line)) and not has_qual
        if is_excluded:
            last_was_excluded = True
            continue

        if has_qual:
            last_was_excluded = False
            grad_year, year_ev = _extract_edu_year_from_line(line)
            institution = _extract_edu_institution_from_text(line)
            # Build concise degree label by stripping trailing year/institution segments
            degree_part = re.split(r'\s*[|–—]\s*|\s+-\s+', line)[0].strip()
            if institution and institution in degree_part:
                degree_part = degree_part.replace(institution, '').strip(' ,.-')
            degree_part = _YEAR_RANGE_RE.sub('', degree_part)
            degree_part = _YEAR_RE.sub('', degree_part)
            degree_part = re.sub(r'\(\s*[-–—]?\s*\)', '', degree_part).strip(' ,.-')
            if not degree_part:
                degree_part = line

            key = (degree_part.lower(), institution.lower(), grad_year)
            if key not in seen_keys:
                seen_keys.add(key)
                records.append({
                    'degree': degree_part,
                    'institution': institution,
                    'graduation_year': grad_year,
                    'degree_evidence': line,
                    'year_evidence': year_ev,
                })
        elif records and not last_was_excluded:
            # Attach continuation institution or year to the most recent undergrad+ record if missing
            last = records[-1]
            if not last['institution']:
                inst = _extract_edu_institution_from_text(line)
                if inst:
                    last['institution'] = inst
            if last['graduation_year'] is None and not last['year_evidence']:
                grad_year, year_ev = _extract_edu_year_from_line(line)
                if grad_year is not None or year_ev:
                    last['graduation_year'] = grad_year
                    last['year_evidence'] = year_ev

    return records


def _is_genuine_experience_evidence(
    line: str,
    *,
    has_responsibilities: bool = False,
    has_verified_entities: bool = False,
) -> bool:
    """Validate whether an evidence candidate represents genuine employment or internship experience."""
    cleaned = _strip_bullet_prefix(line).strip()
    if not cleaned or _NO_EXPERIENCE_LINE_RE.match(cleaned):
        return False
    if _NEGATIVE_OR_SEEKING_EXPERIENCE_RE.search(cleaned):
        return False
    if _SKILL_OR_SUMMARY_CLAIM_RE.search(cleaned):
        return False

    has_internship = bool(_INTERNSHIP_RE.search(cleaned))
    has_duration = bool(_CALENDAR_DATE_RANGE_RE.search(cleaned))
    has_org = bool(
        _ORG_PREPOSITION_RE.search(cleaned)
        or _CORP_SUFFIX_RE.search(cleaned)
        or _ORG_NAME_WITH_SUFFIX_RE.search(cleaned)
        or _ORG_INDICATOR_RE.search(cleaned)
    )
    has_role = bool(
        _BROAD_ROLE_KEYWORD_RE.search(cleaned)
        or _ROLE_CONNECTOR_RE.search(cleaned)
        or _TITLE_LEVEL_PREFIX_RE.search(cleaned)
    )

    # Reject project-style description lines unless they have explicit employment context
    if _PROJECT_DESCRIPTION_LINE_RE.match(cleaned):
        if not ((has_internship or has_role) and (has_org or has_duration)):
            return False

    rem = _EMPLOYMENT_DURATION_RE.sub('', cleaned).strip(' ,–—|-()[]\t')
    if _DEGREE_HINT_RE.search(rem) and not (has_internship or has_role):
        return False

    # Check for multi-part delimiter structure (e.g. Title, Org)
    parts = [p.strip() for p in re.split(r'[,|–—]', rem) if p.strip()]

    # Reject placeholder employers with no role
    if any(_GENERIC_EMPLOYER_PLACEHOLDER_RE.match(p) for p in parts) and not (has_role or has_internship):
        return False

    # Reject skill lists (e.g. Python, React, 2020 - 2024)
    if _is_skill_list(parts):
        return False

    # Reject project artifact pairs (e.g. Campus Portal, Web Application)
    if any(_PROJECT_ARTIFACT_RE.search(p) for p in parts) and not (has_org or has_role or has_internship):
        return False

    has_valid_entity = (
        len(parts) >= 1
        and not any(p.strip().lower() in _TECH_SKILLS_LOWER or _DOMAIN_LABEL_RE.match(p.strip().lower()) for p in parts)
        and not any(_PROJECT_ARTIFACT_RE.search(p) for p in parts)
        and not any(_PROJECT_DESCRIPTION_LINE_RE.match(p) or _PROJECT_ACTION_START_RE.match(p) for p in parts)
        and not any(_DEGREE_HINT_RE.search(p) or _EDUCATION_NOISE_RE.search(p) for p in parts)
        and all(1 <= len(p.split()) <= 6 for p in parts)
    )
    has_multi_part = len(parts) >= 2 and has_valid_entity

    # Every professional employment evidence must have duration, OR genuine employment context (role + org, or (role/org/internship) with corroborated responsibilities)
    if not has_duration and not (has_internship and has_org):
        if (
            not (has_responsibilities and (has_role or has_org or has_internship))
            and not (has_role and has_org)
            and not has_verified_entities
        ):
            return False

    if has_verified_entities and has_valid_entity:
        return True

    # Credible employment context:
    # 1. Organization context with duration
    if has_org and has_duration:
        return True
    # 2. Role context with duration
    if has_role and has_duration:
        return True
    # 3. Internship context
    if has_internship and (has_org or has_duration):
        return True
    # 4. Role and organization context without duration
    if has_role and has_org:
        return True
    # 5. Organization or role context with corroborated responsibilities (even without duration)
    if (has_org or has_role or has_internship) and has_responsibilities:
        return True
    # 6. Unfamiliar role with employer structure, strengthened by responsibilities
    if (has_multi_part or (has_valid_entity and len(parts) == 1)) and has_duration and has_responsibilities:
        return True
    # 7. Genuine work history entry with verified entity, date range, and corroborated responsibilities
    if has_duration and has_responsibilities and (has_role or has_org or has_internship or has_valid_entity):
        return True

    return False


def _normalize_text_for_matching(text: str) -> str:
    """Normalize text by unwrapping line breaks, normalizing dashes/spaces, and lowercasing."""
    s = text.lower()
    s = re.sub(r'-\s*\n\s*', '', s)
    s = re.sub(r'[\u2010-\u2015\u2212]', '-', s)
    s = re.sub(r'\s+', ' ', s)
    return s.strip()


class EmploymentCandidateBlock:
    """Hierarchical candidate block for employment/internship entries."""

    def __init__(
        self,
        block_id: str,
        headers: list[str],
        date_str: str,
        responsibilities: list[str],
        raw_lines: list[str] | None = None,
        parent_employer: str = "",
        parent_employer_evidence: str = "",
        start_line_idx: int = 0,
        end_line_idx: int = 0,
    ):
        self.block_id = block_id
        self.parent_employer = parent_employer.strip()
        self.parent_employer_evidence = parent_employer_evidence.strip()
        self.parent_employer_normalized = _normalize_text_for_matching(self.parent_employer_evidence)
        self.headers = [h.strip() for h in headers if h.strip()]
        self.header_text = " \n ".join(self.headers)
        self.header_normalized = _normalize_text_for_matching(self.header_text)
        self.date_str = date_str.strip()
        self.date_normalized = _normalize_text_for_matching(self.date_str)
        self.responsibilities = [r.strip() for r in responsibilities if r.strip()]
        self.responsibility_text = "\n".join(self.responsibilities)
        self.responsibility_normalized = _normalize_text_for_matching(self.responsibility_text)
        self.raw_lines = raw_lines or []
        self.raw_text = "\n".join(self.raw_lines)
        self.normalized_text = _normalize_text_for_matching(self.raw_text)
        self.start_line_idx = start_line_idx
        self.end_line_idx = end_line_idx

    def to_evidence_str(self) -> str:
        """Format canonical evidence string (Title, [Employer], Dates)."""
        effective_headers = list(self.headers)
        if self.parent_employer and not any(self.parent_employer.lower() in h.lower() for h in effective_headers):
            effective_headers.append(self.parent_employer)
        head = ", ".join(effective_headers)
        if self.date_str and self.date_str in head:
            return head
        if self.date_str and head:
            return f"{head}, {self.date_str}"
        return head or self.date_str

    def __repr__(self) -> str:
        return (
            f"EmploymentCandidateBlock(id={self.block_id!r}, "
            f"parent_employer={self.parent_employer!r}, "
            f"headers={self.headers}, date={self.date_str!r}, "
            f"resps={len(self.responsibilities)})"
        )


EmploymentBlock = EmploymentCandidateBlock


def _is_employer_candidate_line(line: str) -> bool:
    """Check if a line matches an organization/employer pattern without role keywords or dates."""
    cleaned = _strip_bullet_prefix(line).strip()
    if not cleaned or _BULLET_PREFIX_RE.match(line):
        return False
    if _EMPLOYMENT_DURATION_RE.search(cleaned):
        return False
    if _RESPONSIBILITY_ACTION_START_RE.match(cleaned) or _PROSE_SENTENCE_START_RE.match(cleaned):
        return False
    if (
        _NO_EXPERIENCE_LINE_RE.match(cleaned)
        or _NEGATIVE_OR_SEEKING_EXPERIENCE_RE.search(cleaned)
        or _SKILL_OR_SUMMARY_CLAIM_RE.search(cleaned)
        or _SUPERVISOR_OR_CONTACT_METADATA_RE.search(cleaned)
    ):
        return False
    if cleaned.lower() in _GENERIC_SECTION_WORDS or _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(cleaned):
        return False
    if re.match(r'^[a-z](?![A-Z])', cleaned):
        return False
    if _BROAD_ROLE_KEYWORD_RE.search(cleaned) or _TITLE_LEVEL_PREFIX_RE.search(cleaned):
        return False
    if _TRAILING_JUNCTION_RE.search(cleaned) or _LEADING_JUNCTION_RE.search(cleaned):
        return False
    words = cleaned.split()
    if not (1 <= len(words) <= 7):
        return False
    if cleaned.endswith('.') and len(words) >= 4:
        return False
    if (
        _CORP_SUFFIX_RE.search(cleaned)
        or _ORG_INDICATOR_RE.search(cleaned)
        or _ORG_NAME_WITH_SUFFIX_RE.search(cleaned)
        or _ORG_PREPOSITION_RE.search(cleaned)
    ):
        return True
    return False


def _is_standalone_location_line(line: str) -> bool:
    """Return True when a line is purely a location (not a role or organization header)."""
    cleaned = _strip_bullet_prefix(line).strip()
    if not cleaned or not _LOCATION_LINE_RE.match(cleaned):
        return False
    if _BROAD_ROLE_KEYWORD_RE.search(cleaned) or _TITLE_LEVEL_PREFIX_RE.search(cleaned):
        return False
    if _CORP_SUFFIX_RE.search(cleaned) or _ORG_INDICATOR_RE.search(cleaned):
        return False
    return True


def _is_employment_header_line(line: str) -> bool:
    """Check if a line represents a job title or employer entity rather than responsibilities or locations."""
    cleaned = _strip_bullet_prefix(line).strip()
    if not cleaned or _BULLET_PREFIX_RE.match(line):
        return False
    if re.match(r'^[a-z](?![A-Z])', cleaned):
        return False
    if _is_standalone_location_line(cleaned):
        return False
    if _RESPONSIBILITY_ACTION_START_RE.match(cleaned) or _PROSE_SENTENCE_START_RE.match(cleaned):
        return False
    if (
        _NO_EXPERIENCE_LINE_RE.match(cleaned)
        or _NEGATIVE_OR_SEEKING_EXPERIENCE_RE.search(cleaned)
        or _SKILL_OR_SUMMARY_CLAIM_RE.search(cleaned)
        or _SUPERVISOR_OR_CONTACT_METADATA_RE.search(cleaned)
    ):
        return False
    if cleaned.lower() in _GENERIC_SECTION_WORDS:
        return False
    substantive_words = [w for w in cleaned.split() if re.search(r'[A-Za-z0-9]', w)]
    max_words = 12 if (_BROAD_ROLE_KEYWORD_RE.search(cleaned) or _TITLE_LEVEL_PREFIX_RE.search(cleaned)) else 7
    if not (1 <= len(substantive_words) <= max_words):
        return False
    if cleaned.endswith('.') and len(substantive_words) >= 4:
        return False
    return True


def _find_date_anchors(raw_lines: list[str]) -> list[tuple[int, int, str]]:
    """Locate employment duration date anchors across single or multiple lines."""
    anchors: list[tuple[int, int, str]] = []
    i = 0
    n = len(raw_lines)
    while i < n:
        l1 = _strip_bullet_prefix(raw_lines[i]).strip()
        # 1. Single line check
        m1 = _CALENDAR_DATE_RANGE_RE.search(l1)
        if m1:
            matched_text = m1.group(0).strip()
            anchors.append((i, i, matched_text))
            i += 1
            continue

        # 2. Two-line check (e.g. "Aug 2007 to" / "Current", or "Nov 2012 -" / "Present")
        if i + 1 < n:
            l2 = _strip_bullet_prefix(raw_lines[i + 1]).strip()
            if re.search(r'(?:19\d{2}|20[0-3]\d|[A-Za-z]{3,9}\.?,?\s+\d{4}|[-–—]|to\b)\s*$', l1, re.I):
                combined_2 = f"{l1} {l2}"
                m2 = _CALENDAR_DATE_RANGE_RE.search(combined_2)
                if m2:
                    matched_text = m2.group(0).strip()
                    anchors.append((i, i + 1, matched_text))
                    i += 2
                    continue

        # 3. Three-line check (e.g. "Aug 2007" / "to" / "Current")
        if i + 2 < n:
            l2 = _strip_bullet_prefix(raw_lines[i + 1]).strip()
            l3 = _strip_bullet_prefix(raw_lines[i + 2]).strip()
            if l2.lower() in {"to", "-", "–", "—", "till", "until"}:
                combined_3 = f"{l1} {l2} {l3}"
                m3 = _CALENDAR_DATE_RANGE_RE.search(combined_3)
                if m3:
                    anchors.append((i, i + 2, m3.group(0).strip()))
                    i += 3
                    continue

        i += 1
    return anchors


def _extract_local_header_entities(headers: list[str]) -> tuple[str, str, str]:
    """Extract (title, employer, employer_evidence_line) strictly from local header lines without parent context."""
    title = ""
    employer = ""
    employer_evidence = ""

    for h in headers:
        if _SUPERVISOR_OR_CONTACT_METADATA_RE.search(h) or _is_standalone_location_line(h):
            continue
        parts = [p.strip() for p in re.split(r'[,|–—]', h) if p.strip()]
        if len(parts) >= 2:
            p0, p1 = parts[0], parts[1]
            p0_is_role = bool(_BROAD_ROLE_KEYWORD_RE.search(p0) or _TITLE_LEVEL_PREFIX_RE.search(p0))
            p1_is_role = bool(_BROAD_ROLE_KEYWORD_RE.search(p1) or _TITLE_LEVEL_PREFIX_RE.search(p1))
            p0_is_org = bool(
                _is_employer_candidate_line(p0)
                or _CORP_SUFFIX_RE.search(p0)
                or _ORG_INDICATOR_RE.search(p0)
                or (p1_is_role and not p0_is_role and 1 <= len(p0.split()) <= 6 and not _EMPLOYMENT_DURATION_RE.search(p0))
            )
            p1_is_org = bool(
                _is_employer_candidate_line(p1)
                or _CORP_SUFFIX_RE.search(p1)
                or _ORG_INDICATOR_RE.search(p1)
                or (p0_is_role and not p1_is_role and 1 <= len(p1.split()) <= 6 and not _EMPLOYMENT_DURATION_RE.search(p1))
            )
            if _TRAILING_JUNCTION_RE.search(p0) or _LEADING_JUNCTION_RE.search(p0) or _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(p0) or re.match(r'^(?:[A-Z]{2}|state|usa|us|uk|country)$', p0, re.I):
                p0_is_org = False
            if _TRAILING_JUNCTION_RE.search(p1) or _LEADING_JUNCTION_RE.search(p1) or _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(p1) or re.match(r'^(?:[A-Z]{2}|state|usa|us|uk|country)$', p1, re.I):
                p1_is_org = False

            if not p0_is_role and not p1_is_role and _CORP_SUFFIX_RE.search(h):
                if not employer:
                    employer = h
                    employer_evidence = h
                continue

            if p0_is_role and not title:
                title = p0
                if p1_is_org and not employer:
                    employer = re.split(r'[,|–—]', h, maxsplit=1)[1].strip()
                    employer_evidence = h
            elif p1_is_role and not title:
                title = p1
                if p0_is_org and not employer:
                    employer = p0
                    employer_evidence = h
            elif p0_is_org and not employer:
                employer = p0
                employer_evidence = h
                if p1_is_role and not title:
                    title = p1
            elif p1_is_org and not employer:
                employer = p1
                employer_evidence = h
                if p0_is_role and not title:
                    title = p0
            else:
                if not title and not _LOCATION_LINE_RE.match(h):
                    title = p0
        else:
            if _LOCATION_LINE_RE.match(h):
                continue
            is_role = bool(_BROAD_ROLE_KEYWORD_RE.search(h) or _TITLE_LEVEL_PREFIX_RE.search(h))
            is_org = bool(
                _is_employer_candidate_line(h)
                or _CORP_SUFFIX_RE.search(h)
                or _ORG_INDICATOR_RE.search(h)
            )

            if is_role and not title:
                title = h
            elif is_org and not employer:
                employer = h
                employer_evidence = h

    if title and not employer:
        for h in headers:
            candidate = _strip_bullet_prefix(h).strip()
            candidate_norm = _normalize_text_for_matching(candidate)
            if (
                not candidate
                or candidate_norm == _normalize_text_for_matching(title)
                or _BULLET_PREFIX_RE.match(h)
                or _EMPLOYMENT_DURATION_RE.search(candidate)
                or _LOCATION_LINE_RE.match(candidate)
                or _SUPERVISOR_OR_CONTACT_METADATA_RE.search(candidate)
                or _BROAD_ROLE_KEYWORD_RE.search(candidate)
                or _TITLE_LEVEL_PREFIX_RE.search(candidate)
                or _STANDALONE_JOB_TITLE_RE.match(candidate)
                or _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(candidate)
                or candidate.lower() in _GENERIC_SECTION_WORDS
                or _RESPONSIBILITY_ACTION_START_RE.match(candidate)
                or _PROSE_SENTENCE_START_RE.match(candidate)
            ):
                continue
            words = candidate.split()
            if not (1 <= len(words) <= 7) or (candidate.endswith(".") and len(words) >= 4):
                continue
            employer = candidate
            employer_evidence = h
            break

    if employer and (_TRAILING_JUNCTION_RE.search(employer) or _LEADING_JUNCTION_RE.search(employer) or _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(employer)):
        employer = ""
        employer_evidence = ""
    if title and (_TRAILING_JUNCTION_RE.search(title) or _LEADING_JUNCTION_RE.search(title) or _LOCATION_LINE_RE.match(title)):
        title = ""

    return title, employer, employer_evidence


def _merge_wrapped_responsibility_lines(lines: list[str]) -> list[str]:
    """Unwrap hyphenation and merge wrapped continuation lines without joining separate bullets or sentences."""
    unwrapped = _unwrap_hyphenated_lines(lines)
    merged: list[str] = []
    for line in unwrapped:
        is_bullet = bool(_BULLET_PREFIX_RE.match(line))
        is_meta = _is_standalone_location_line(line) or bool(_SUPERVISOR_OR_CONTACT_METADATA_RE.search(line))
        if merged and not is_bullet and not is_meta:
            prev = merged[-1]
            prev_cleaned = _strip_bullet_prefix(prev).strip()
            prev_is_meta = _is_standalone_location_line(prev) or bool(_SUPERVISOR_OR_CONTACT_METADATA_RE.search(prev))
            if not prev_is_meta and prev_cleaned and not prev_cleaned.endswith((".", "!", "?")):
                starts_lowercase = bool(re.match(r"^[a-z]", line))
                prev_incomplete = bool(_CONTINUATION_TAIL_RE.search(prev_cleaned)) or prev_cleaned.count("(") > prev_cleaned.count(")")
                is_new_action_or_heading = bool(
                    _RESPONSIBILITY_ACTION_START_RE.match(line)
                    or _PROSE_SENTENCE_START_RE.match(line)
                )
                if starts_lowercase or (prev_incomplete and not is_new_action_or_heading):
                    merged[-1] = f"{prev.rstrip()} {line.strip()}"
                    continue
        merged.append(line)
    return merged


def _split_employment_blocks(
    raw_lines: list[str],
    global_line_indices: list[int] | None = None,
    include_undated: bool = False,
) -> list[EmploymentCandidateBlock]:
    """Segment section lines into candidate blocks; undated entries are opt-in."""
    date_anchors = _find_date_anchors(raw_lines)

    # Map section-relative line index to global line index (returns -1 when provenance unavailable)
    def _to_global(local_idx: int) -> int:
        if global_line_indices is not None and 0 <= local_idx < len(global_line_indices):
            return global_line_indices[local_idx]
        return -1

    date_anchor_starts = {start for start, _, _ in date_anchors}
    date_anchor_lines = {
        line_idx
        for start, end, _ in date_anchors
        for line_idx in range(start, end + 1)
    }

    def _undated_block_at(start_idx: int) -> tuple[EmploymentCandidateBlock, int] | None:
        if start_idx >= len(raw_lines):
            return None
        first = raw_lines[start_idx].strip()
        if (
            not first
            or _BULLET_PREFIX_RE.match(raw_lines[start_idx])
            or not _is_employment_header_line(first)
            or _EMPLOYMENT_DURATION_RE.search(first)
            or start_idx in date_anchor_lines
        ):
            return None

        title, employer, _ = _extract_local_header_entities([first])
        end_idx = start_idx
        headers = [first]
        if not title or not employer:
            if start_idx + 1 >= len(raw_lines):
                return None
            second = raw_lines[start_idx + 1].strip()
            if (
                not second
                or _BULLET_PREFIX_RE.match(raw_lines[start_idx + 1])
                or not _is_employment_header_line(second)
                or _EMPLOYMENT_DURATION_RE.search(second)
                or start_idx + 1 in date_anchor_lines
            ):
                return None
            first_title = title
            second_title, _, _ = _extract_local_header_entities([second])
            if bool(first_title) == bool(second_title):
                return None
            headers.append(second)
            title, employer, _ = _extract_local_header_entities(headers)
            if not title or not employer:
                return None
            grounded_title = first_title or second_title
            if _normalize_text_for_matching(title) != _normalize_text_for_matching(grounded_title):
                return None
            end_idx += 1

        block = EmploymentCandidateBlock(
            block_id=f"emp_block_{start_idx}",
            headers=headers,
            date_str="",
            responsibilities=[],
            raw_lines=raw_lines[start_idx:end_idx + 1],
            start_line_idx=_to_global(start_idx),
            end_line_idx=_to_global(end_idx),
        )
        return block, end_idx

    if not date_anchors:
        if not include_undated:
            return []
        blocks: list[EmploymentCandidateBlock] = []
        line_idx = 0
        while line_idx < len(raw_lines):
            undated = _undated_block_at(line_idx)
            if undated is None:
                line_idx += 1
                continue
            block, end_idx = undated
            block.block_id = f"emp_block_{len(blocks)}"
            blocks.append(block)
            line_idx = end_idx + 1
        return blocks

    # 1. Identify standalone employer heading candidates in the section.
    standalone_employers: list[tuple[int, str, str]] = []  # (local_line_idx, emp_name, raw_line)
    for i, line in enumerate(raw_lines):
        cleaned = _strip_bullet_prefix(line).strip()
        if not cleaned or _BULLET_PREFIX_RE.match(line) or re.match(r'^[a-z](?![A-Z])', cleaned):
            continue
        if _EMPLOYMENT_DURATION_RE.search(cleaned):
            continue
        if _RESPONSIBILITY_ACTION_START_RE.match(cleaned) or _PROSE_SENTENCE_START_RE.match(cleaned):
            continue
        if (
            _NO_EXPERIENCE_LINE_RE.match(cleaned)
            or _NEGATIVE_OR_SEEKING_EXPERIENCE_RE.search(cleaned)
            or _SKILL_OR_SUMMARY_CLAIM_RE.search(cleaned)
        ):
            continue
        if _BROAD_ROLE_KEYWORD_RE.search(cleaned) or _TITLE_LEVEL_PREFIX_RE.search(cleaned):
            continue
        words = cleaned.split()
        if not (1 <= len(words) <= 7) or (cleaned.endswith('.') and len(words) >= 4):
            continue

        is_emp_candidate = _is_employer_candidate_line(cleaned)
        following_anchors = [a for a in date_anchors if a[0] > i]
        if is_emp_candidate or len(following_anchors) >= 2:
            standalone_employers.append((i, cleaned, line.strip()))

    # 2. Build initial candidate blocks for each date anchor
    blocks: list[EmploymentCandidateBlock] = []
    local_bounds: list[tuple[int, int]] = []
    used_indices: set[int] = set()

    for idx_num, (start_d_idx, end_d_idx, date_str) in enumerate(date_anchors):
        if start_d_idx in used_indices:
            continue

        inline_head_parts: list[str] = []
        for line_idx in range(start_d_idx, end_d_idx + 1):
            cl = _strip_bullet_prefix(raw_lines[line_idx]).strip()
            rem = _EMPLOYMENT_DURATION_RE.sub('', cl).strip(' ,–—|-()[]\t')
            if rem and rem.lower() not in {"to", "-", "–", "—", "till", "until"}:
                if not _PURE_DATE_TOKEN_RE.match(rem):
                    inline_head_parts.append(rem)
        inline_head = ", ".join(inline_head_parts)
        inline_head_has_role = bool(
            inline_head
            and (_BROAD_ROLE_KEYWORD_RE.search(inline_head) or _TITLE_LEVEL_PREFIX_RE.search(inline_head))
        )

        # Backward header search before start_d_idx
        backward_headers: list[str] = []
        backward_indices: list[int] = []
        skipped_meta_indices: list[int] = []
        j = start_d_idx - 1
        while j >= 0 and len(backward_headers) < 3:
            if j in used_indices or _BULLET_PREFIX_RE.match(raw_lines[j]):
                break
            if _EMPLOYMENT_DURATION_RE.search(raw_lines[j]):
                break
            if _SUPERVISOR_OR_CONTACT_METADATA_RE.search(raw_lines[j]) or _is_standalone_location_line(raw_lines[j]):
                skipped_meta_indices.append(j)
                j -= 1
                continue
            if not _is_employment_header_line(raw_lines[j]):
                break
            line_j_clean = _strip_bullet_prefix(raw_lines[j]).strip()
            curr_is_role = bool(_BROAD_ROLE_KEYWORD_RE.search(line_j_clean) or _TITLE_LEVEL_PREFIX_RE.search(line_j_clean))
            curr_is_emp = bool(
                _is_employer_candidate_line(line_j_clean)
                or _CORP_SUFFIX_RE.search(line_j_clean)
                or _ORG_INDICATOR_RE.search(line_j_clean)
                or _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(line_j_clean)
            )
            has_role = bool(
                inline_head_has_role
                or any(
                    bool(_BROAD_ROLE_KEYWORD_RE.search(h) or _TITLE_LEVEL_PREFIX_RE.search(h))
                    for h in backward_headers
                )
            )
            # Boundary safeguard: if we already captured a role, a preceding role belongs to an earlier employment record
            if curr_is_role and has_role:
                break
            # Do not accept unrelated prose as a 3rd line: require either role or org indicator
            if len(backward_headers) >= 2 and not (curr_is_role or curr_is_emp):
                break
            backward_headers.insert(0, line_j_clean)
            backward_indices.append(j)
            j -= 1

        header_title, _, _ = _extract_local_header_entities(
            backward_headers + ([inline_head] if inline_head else [])
        )

        # Forward header search after end_d_idx
        forward_headers: list[str] = []
        forward_indices: list[int] = []
        forward_meta_indices: list[int] = []
        j = end_d_idx + 1
        while j < len(raw_lines) and (len(backward_headers) + (1 if inline_head else 0) + len(forward_headers)) < 4:
            if j in used_indices or _BULLET_PREFIX_RE.match(raw_lines[j]):
                break
            if _EMPLOYMENT_DURATION_RE.search(raw_lines[j]):
                break
            line_j = raw_lines[j]
            if _SUPERVISOR_OR_CONTACT_METADATA_RE.search(line_j) or _is_standalone_location_line(line_j):
                forward_meta_indices.append(j)
                skipped_meta_indices.append(j)
                j += 1
                continue
            line_j_clean = _strip_bullet_prefix(line_j).strip()
            is_j_role = bool(_BROAD_ROLE_KEYWORD_RE.search(line_j_clean) or _TITLE_LEVEL_PREFIX_RE.search(line_j_clean))
            header_title_so_far, header_emp_so_far, _ = _extract_local_header_entities(
                backward_headers + ([inline_head] if inline_head else []) + forward_headers
            )
            next_is_role = bool(
                j + 1 < len(raw_lines)
                and not _BULLET_PREFIX_RE.match(raw_lines[j + 1])
                and (_BROAD_ROLE_KEYWORD_RE.search(raw_lines[j + 1]) or _TITLE_LEVEL_PREFIX_RE.search(raw_lines[j + 1]))
            )
            has_role_context = bool(header_title_so_far or inline_head_has_role or next_is_role)
            words_j = line_j_clean.split()
            is_prose_gerund = bool(len(words_j) >= 2 and re.match(r'^[A-Za-z]+ing$', words_j[0]))
            is_j_org = bool(
                _is_employer_candidate_line(line_j_clean)
                or _CORP_SUFFIX_RE.search(line_j_clean)
                or _ORG_INDICATOR_RE.search(line_j_clean)
                or _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(line_j_clean)
                or (
                    not header_emp_so_far
                    and has_role_context
                    and not is_j_role
                    and not is_prose_gerund
                    and not _DUTY_ACTION_CLAUSE_RE.match(line_j_clean)
                    and _is_employment_header_line(line_j)
                    and re.match(r'^[A-Z]', line_j_clean)
                    and 1 <= len(words_j) <= 4
                    and not line_j_clean.endswith(('.', ',', ';', ':'))
                )
            )
            if include_undated and header_title and _undated_block_at(j):
                break
            if not (is_j_role or is_j_org):
                break
            forward_headers.append(_strip_bullet_prefix(raw_lines[j]).strip())
            forward_indices.append(j)
            j += 1

        headers: list[str] = []
        headers.extend(backward_headers)
        if inline_head:
            headers.append(inline_head)
        headers.extend(forward_headers)

        header_indices = list(range(start_d_idx, end_d_idx + 1)) + backward_indices + forward_indices
        header_max_idx = max(header_indices + forward_meta_indices)
        start_body = header_max_idx + 1

        end_body = len(raw_lines)
        if idx_num + 1 < len(date_anchors):
            next_start_idx = date_anchors[idx_num + 1][0]
            next_backward_count = 0
            k = next_start_idx - 1
            has_role_title = False
            while k >= start_body and next_backward_count < 4:
                line_k = raw_lines[k]
                if _BULLET_PREFIX_RE.match(line_k) or _EMPLOYMENT_DURATION_RE.search(line_k):
                    break
                if _SUPERVISOR_OR_CONTACT_METADATA_RE.search(line_k) or _is_standalone_location_line(line_k):
                    next_backward_count += 1
                    k -= 1
                    continue
                if not _is_employment_header_line(line_k):
                    break
                line_k_clean = _strip_bullet_prefix(line_k).strip()
                is_k_role = bool(_BROAD_ROLE_KEYWORD_RE.search(line_k_clean) or _TITLE_LEVEL_PREFIX_RE.search(line_k_clean))
                is_k_org = bool(_is_employer_candidate_line(line_k_clean) or _CORP_SUFFIX_RE.search(line_k_clean) or _ORG_INDICATOR_RE.search(line_k_clean))
                if has_role_title and not is_k_org:
                    break
                if is_k_role:
                    has_role_title = True
                next_backward_count += 1
                k -= 1
            end_body = next_start_idx - next_backward_count

        if include_undated:
            for candidate_idx in range(start_body, end_body):
                if candidate_idx in used_indices:
                    continue
                if _undated_block_at(candidate_idx):
                    end_body = candidate_idx
                    break

        resps = _merge_wrapped_responsibility_lines([
            raw_lines[k].strip() for k in range(start_body, end_body)
            if raw_lines[k].strip()
        ])

        for d_idx in range(start_d_idx, end_d_idx + 1):
            used_indices.add(d_idx)
        for idx in backward_indices:
            used_indices.add(idx)
        for idx in skipped_meta_indices:
            used_indices.add(idx)
        for idx in forward_indices:
            used_indices.add(idx)
        for idx in range(start_body, end_body):
            used_indices.add(idx)

        min_line = min(header_indices)
        max_line = max(header_indices + [end_body - 1]) if end_body > start_body else max(header_indices)
        all_block_lines = [raw_lines[idx] for idx in range(min_line, max_line + 1)]

        local_bounds.append((min_line, max_line))
        block_id = f"emp_block_{len(blocks)}"
        blocks.append(
            EmploymentCandidateBlock(
                block_id=block_id,
                headers=headers,
                date_str=date_str,
                responsibilities=resps,
                raw_lines=all_block_lines,
                parent_employer="",
                parent_employer_evidence="",
                start_line_idx=_to_global(min_line),
                end_line_idx=_to_global(max_line),
            )
        )

    # 3. Structural employer inheritance & conflict resolution across blocks
    active_parent_emp = ""
    active_parent_ev = ""
    last_block_end_line = -1

    if blocks and standalone_employers and local_bounds:
        preceding = [se for se in standalone_employers if se[0] < local_bounds[0][0]]
        if preceding:
            active_parent_emp = preceding[-1][1]
            active_parent_ev = preceding[-1][2]

    for b, (loc_start, loc_end) in zip(blocks, local_bounds):
        # Check for intervening standalone employer heading between previous block and this block
        intervening_se = [
            se for se in standalone_employers
            if last_block_end_line < se[0] < loc_start
        ]
        if intervening_se:
            active_parent_emp = intervening_se[-1][1]
            active_parent_ev = intervening_se[-1][2]

        last_block_end_line = loc_end

        local_title, local_emp, local_ev = _extract_local_header_entities(b.headers)
        if local_emp:
            norm_local = _normalize_text_for_matching(local_emp)
            norm_active = _normalize_text_for_matching(active_parent_emp) if active_parent_emp else ""

            if norm_active and norm_local != norm_active:
                # Explicit conflict with prior parent employer: do not inherit old parent.
                active_parent_emp = local_emp
                active_parent_ev = local_ev or local_emp
                b.parent_employer = local_emp
                b.parent_employer_evidence = local_ev or local_emp
                b.parent_employer_normalized = _normalize_text_for_matching(local_ev or local_emp)
            else:
                active_parent_emp = local_emp
                active_parent_ev = local_ev or local_emp
                b.parent_employer = active_parent_emp
                b.parent_employer_evidence = active_parent_ev
                b.parent_employer_normalized = _normalize_text_for_matching(active_parent_ev or active_parent_emp)
        else:
            # Block lacks an explicit local employer header: inherit active parent employer context.
            if active_parent_emp:
                b.parent_employer = active_parent_emp
                b.parent_employer_evidence = active_parent_ev
                b.parent_employer_normalized = _normalize_text_for_matching(active_parent_ev or active_parent_emp)

    if include_undated:
        for line_idx in range(len(raw_lines)):
            if line_idx in used_indices or line_idx in date_anchor_lines:
                continue
            undated = _undated_block_at(line_idx)
            if undated is None:
                continue
            block, end_idx = undated
            if end_idx + 1 in date_anchor_starts:
                continue
            if any(idx in used_indices for idx in range(line_idx, end_idx + 1)):
                continue
            blocks.append(block)
            local_bounds.append((line_idx, end_idx))
            used_indices.update(range(line_idx, end_idx + 1))

        blocks = [
            block for _, block in sorted(
                zip(local_bounds, blocks),
                key=lambda pair: pair[0][0],
            )
        ]
        for idx, block in enumerate(blocks):
            block.block_id = f"emp_block_{idx}"

    return blocks


_CORP_STOP_WORDS = {
    'inc', 'corp', 'corporation', 'llc', 'ltd', 'limited', 'pvt', 'private',
    'co', 'company', 'the', 'and', '&', 'at', 'in', 'of', 'for', 'group',
    'services', 'solutions', 'technologies', 'consulting', 'enterprises',
    'systems', 'labs', 'international', 'global',
}

_ROLE_STOP_WORDS = {
    'the', 'and', '&', 'of', 'for', 'in', 'at', 'a', 'an', 'to', 'with',
}


def _is_from_projects_or_skills(
    item: str,
    sections: dict[str, list[str]],
    project_names: set[str],
) -> bool:
    """Check if an evidence candidate actually originated from Projects or Skills sections or matches a project."""
    item_lower = item.lower().strip()
    exp_text = " ".join(sections.get('experience', []) + sections.get('internships', [])).lower()
    proj_text = " ".join(sections.get('projects', [])).lower()
    skills_text = " ".join(sections.get('skills', [])).lower()

    rem = _EMPLOYMENT_DURATION_RE.sub('', item).strip(' ,–—|-()[]\t').lower()

    # 1. Section provenance: if the entity is found in experience sections, it is genuine experience
    if rem and rem in exp_text:
        return False

    # 2. Check if an extracted project name matches an exact candidate component
    parts = [p.strip().lower() for p in re.split(r'[,|–—]', item_lower) if p.strip()]
    for p_name in project_names:
        if p_name and len(p_name) >= 3:
            if p_name in parts:
                if rem and rem not in exp_text:
                    return True

    # 3. If resume has recognized project/skills sections but no experience sections at all
    has_exp_section = bool(sections.get('experience') or sections.get('internships'))
    has_other_sections = bool(sections.get('projects') or sections.get('skills') or sections.get('education'))
    if not has_exp_section and has_other_sections:
        return True

    # 4. If the core phrase of item appears in projects or skills section and not in experience section
    if rem and len(rem) >= 4:
        if (rem in proj_text or rem in skills_text) and rem not in exp_text:
            return True

    return False


def _verify_employer_in_block(
    employer_candidate: str,
    block: EmploymentCandidateBlock,
) -> tuple[bool, str, str]:
    """Verify an employer candidate strictly against block header lines or parent employer header.

    Returns (is_verified, verified_employer_name, evidence_source) where
    evidence_source is 'header', 'parent_employer', or ''.
    """
    emp_clean = employer_candidate.strip()
    if not emp_clean or _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(emp_clean):
        if block.parent_employer and block.parent_employer_normalized and not _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(block.parent_employer):
            return True, block.parent_employer, "parent_employer"
        return False, "", ""

    norm_emp = _normalize_text_for_matching(emp_clean) if emp_clean else ""

    # Employer MUST be grounded in header lines or parent employer line, NEVER in responsibility prose
    header_employer = _extract_local_header_entities(block.headers)[1]
    checks: list[tuple[str, str, str]] = []
    if header_employer and not _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(header_employer):
        header_target = _normalize_text_for_matching(header_employer)
        checks.append((header_target, header_employer, "header"))
    if block.parent_employer and block.parent_employer_evidence and not _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(block.parent_employer):
        checks.append((
            block.parent_employer_normalized,
            block.parent_employer,
            "parent_employer",
        ))

    if norm_emp:
        core_tokens = [
            w for w in re.findall(r'\b[a-z0-9]+\b', norm_emp)
            if w not in _CORP_STOP_WORDS and len(w) >= 2
        ]
        is_short_acronym = len(norm_emp.split()) == 1 and len(norm_emp) <= 4

        for target_text, verified_name, source in checks:
            if not target_text:
                continue

            # A. Short acronym check with word boundaries (e.g. \b[i][b][m]\b)
            if is_short_acronym:
                if re.search(r'\b' + re.escape(norm_emp) + r'\b', target_text):
                    return True, verified_name, source
                continue

            # B. Full multi-word phrase exact match with word boundaries
            if re.search(r'\b' + re.escape(norm_emp) + r'\b', target_text):
                return True, verified_name, source

            # C. Core-token match only when every informative token is supported.
            if core_tokens and (source != "header" or header_employer):
                matching_core = sum(
                    1 for w in core_tokens
                    if re.search(r'\b' + re.escape(w) + r'\b', target_text)
                )
                if matching_core == len(core_tokens):
                    return True, verified_name, source

    # D. If candidate employer was empty, check if candidate block has an independently grounded parent employer
    if not norm_emp and block.parent_employer and block.parent_employer_normalized and not _GENERIC_EMPLOYER_PLACEHOLDER_RE.match(block.parent_employer):
        return True, block.parent_employer, "parent_employer"

    return False, "", ""


_TITLE_SYNONYMS = {
    'sr': 'senior',
    'jr': 'junior',
    'mgr': 'manager',
    'asst': 'assistant',
    'assoc': 'associate',
    'dir': 'director',
    'vp': 'vice president',
}


def _canonicalize_title_for_matching(text: str) -> str:
    norm = _normalize_text_for_matching(text)
    tokens = re.findall(r'\b[a-z0-9]+\b', norm)
    return " ".join(_TITLE_SYNONYMS.get(tok, tok) for tok in tokens)


def _verify_title_in_block(
    title_candidate: str,
    block: EmploymentCandidateBlock,
) -> tuple[bool, str]:
    """Verify a job title candidate strictly against block header lines using word-boundary safeguards."""
    t_clean = title_candidate.strip()
    if not t_clean:
        return False, ""
    norm_t = _normalize_text_for_matching(t_clean)
    if not norm_t:
        return False, ""

    # Job title MUST be grounded in header lines, NEVER in responsibility prose
    header_target = block.header_normalized
    if not header_target:
        return False, ""

    canon_t = _canonicalize_title_for_matching(t_clean)
    canon_header = _canonicalize_title_for_matching(block.header_text)

    is_short_acronym = len(norm_t.split()) == 1 and len(norm_t) <= 4
    # A. Short acronym check with word boundaries (e.g. \b[p][m]\b, \b[s][d][e]\b)
    if is_short_acronym:
        if re.search(r'\b' + re.escape(norm_t) + r'\b', header_target):
            return True, t_clean
        return False, ""

    # B. Exact phrase match with word boundaries in header lines (supports harmless abbreviations)
    if re.search(r'\b' + re.escape(norm_t) + r'\b', header_target):
        return True, t_clean
    if canon_t and re.search(r'\b' + re.escape(canon_t) + r'\b', canon_header):
        return True, t_clean

    return False, ""


_DATE_SPLIT_RE = re.compile(r'\s*(?:-|–|—|\bto\b|\btill\b|\buntil\b)\s*', re.IGNORECASE)
_PRESENT_RE = re.compile(r'\b(?:present|current(?:ly)?|ongoing|now|till\s+date|to\s+date)\b', re.IGNORECASE)
_MONTH_NORM_MAP = {
    'january': 'jan', 'jan': 'jan', '01': 'jan', '1': 'jan',
    'february': 'feb', 'feb': 'feb', '02': 'feb', '2': 'feb',
    'march': 'mar', 'mar': 'mar', '03': 'mar', '3': 'mar',
    'april': 'apr', 'apr': 'apr', '04': 'apr', '4': 'apr',
    'may': 'may', '05': 'may', '5': 'may',
    'june': 'jun', 'jun': 'jun', '06': 'jun', '6': 'jun',
    'july': 'jul', 'jul': 'jul', '07': 'jul', '7': 'jul',
    'august': 'aug', 'aug': 'aug', '08': 'aug', '8': 'aug',
    'september': 'sep', 'sep': 'sep', 'sept': 'sep', '09': 'sep', '9': 'sep',
    'october': 'oct', 'oct': 'oct', '10': 'oct',
    'november': 'nov', 'nov': 'nov', '11': 'nov',
    'december': 'dec', 'dec': 'dec', '12': 'dec',
}


def _normalize_date_part(part: str) -> tuple[str, str]:
    """Extract (normalized_month, year) or ('present', '') from a single date endpoint."""
    cleaned = part.strip().lower().rstrip(' ,.')
    if _PRESENT_RE.search(cleaned):
        return ('present', '')
    yr_m = _YEAR_RE.search(cleaned)
    yr = yr_m.group(0) if yr_m else ''
    month = ''
    tokens = re.findall(r'[a-z0-9]+', cleaned)
    for tok in tokens:
        if tok != yr and tok in _MONTH_NORM_MAP:
            month = _MONTH_NORM_MAP[tok]
            break
    return (month, yr)


def _dates_match(cand_date: str, anchor_date: str, *, allow_missing_candidate: bool = False) -> tuple[bool, str]:
    """Match candidate date against anchor date enforcing start/end compatibility."""
    c_clean = cand_date.strip()
    a_clean = anchor_date.strip()
    if not a_clean:
        return False, ""

    a_parts = _DATE_SPLIT_RE.split(a_clean)
    if len(a_parts) < 2:
        a_m, a_y = _normalize_date_part(a_parts[0])
        if not c_clean:
            return (True, a_clean) if allow_missing_candidate else (False, "")
        c_m, c_y = _normalize_date_part(c_clean)
        if a_y and c_y and a_y != c_y:
            return False, ""
        if a_m and c_m and a_m != c_m:
            return False, ""
        return True, a_clean

    a_start_m, a_start_y = _normalize_date_part(a_parts[0])
    a_end_m, a_end_y = _normalize_date_part(a_parts[1])

    # Missing candidate date -> use canonical anchor date (only when allowed)
    if not c_clean:
        return (True, a_clean) if allow_missing_candidate else (False, "")

    c_parts = _DATE_SPLIT_RE.split(c_clean)
    # If candidate only provided a single component, it is incomplete
    if len(c_parts) < 2:
        if not allow_missing_candidate:
            return False, ""
        c_m, c_y = _normalize_date_part(c_parts[0])
        if c_y and a_start_y and c_y != a_start_y and c_y != a_end_y:
            return False, ""
        return True, a_clean

    c_start_m, c_start_y = _normalize_date_part(c_parts[0])
    c_end_m, c_end_y = _normalize_date_part(c_parts[1])

    # Start date compatibility: years must match if both present
    if a_start_y and c_start_y and a_start_y != c_start_y:
        return False, ""
    if a_start_m and c_start_m and a_start_m != c_start_m:
        return False, ""

    # End date compatibility
    if a_end_m == 'present' or c_end_m == 'present':
        if a_end_m != c_end_m:
            return False, ""
    else:
        if a_end_y and c_end_y and a_end_y != c_end_y:
            return False, ""
        if a_end_m and c_end_m and a_end_m != c_end_m:
            return False, ""

    return True, a_clean


def _is_current_from_verified_date(date_text: str) -> bool | None:
    """Derive current status only when the verified end date is interpretable."""
    cleaned = date_text.strip()
    if not cleaned:
        return None
    if re.search(r'\b(?:present|current(?:ly)?|ongoing|now|till\s+date|to\s+date)\s*$', cleaned, re.I):
        return True

    date_parts = _DATE_SPLIT_RE.split(cleaned)
    if len(date_parts) != 2:
        return None
    end_month, end_year = _normalize_date_part(date_parts[1])
    if end_month == "present":
        return True
    if not end_year:
        return None

    now = datetime.now()
    end_year_num = int(end_year)
    if end_year_num < now.year:
        return False
    if end_year_num == now.year:
        month_num = next(
            (int(key) for key, value in _MONTH_NORM_MAP.items() if key.isdigit() and value == end_month),
            None,
        )
        if month_num is not None and month_num < now.month:
            return False
    return None


def _is_valid_responsibility_line(line: str) -> bool:
    """Conservative admission check for a single responsibility evidence line."""
    cleaned = _strip_bullet_prefix(line).strip()
    if not cleaned:
        return False
    if _is_standalone_location_line(cleaned):
        return False
    if _NEGATIVE_OR_SEEKING_EXPERIENCE_RE.search(cleaned):
        return False
    if _COMPANY_DESCRIPTION_EVIDENCE_RE.match(cleaned):
        return False
    if _GENERIC_COMPANY_DESCRIPTION_EVIDENCE_RE.match(cleaned):
        return False
    return True


def _verify_candidate_block_record(
    rec: object,
    block: EmploymentCandidateBlock,
    sections: dict[str, list[str]] | None = None,
    project_names: set[str] | None = None,
) -> str | None:
    """Independently ground a structured employment record against a specific EmploymentCandidateBlock.

    Requires at least one verified employment entity (title or employer).
    Rejects ungrounded or invented entities and evidence originating from Projects or Skills.
    For single-entity records, requires corroborated responsibilities or date range.
    Does not require dates to be present for a genuine employment record to be retained or verified.
    Clears unverified title and employer values rather than preserving partial matches.
    Updates record in-place and returns canonical evidence string if genuine, else None.
    """
    def _get(field: str) -> str:
        if isinstance(rec, dict):
            val = rec.get(field, "")
        else:
            val = getattr(rec, field, "")
        return str(val).strip() if val is not None else ""

    def _set(field: str, val: object) -> None:
        if isinstance(rec, dict):
            rec[field] = val
        elif hasattr(rec, field):
            setattr(rec, field, val)
        else:
            try:
                setattr(rec, field, val)
            except Exception:
                pass

    cand_title = _get("title_evidence") or _get("job_title")
    cand_emp = _get("employer_evidence") or _get("employer")
    cand_date = _get("date_evidence") or f"{_get('start_date')} to {_get('end_date')}".strip(" to")

    # 1. Date verification
    date_verified = False
    final_date = ""
    if block.date_str:
        date_ok, canonical_date = _dates_match(cand_date, block.date_str, allow_missing_candidate=True)
        if not date_ok:
            return None
        date_verified = True
        final_date = canonical_date
    else:
        # Undated block: accept grounded candidate date if found in block text, else keep empty
        if cand_date and _normalize_text_for_matching(cand_date) in block.normalized_text:
            final_date = cand_date
            date_verified = True
        else:
            final_date = ""
            date_verified = False

    # 2. Title verification (restricted strictly to block header lines)
    title_verified, verified_title = _verify_title_in_block(cand_title, block)
    final_title = verified_title if title_verified else ""

    # 3. Employer verification (restricted strictly to block header lines or parent employer header)
    emp_verified, verified_emp, emp_source = _verify_employer_in_block(cand_emp, block)
    final_emp = verified_emp if emp_verified else ""

    # 4. Responsibility corroboration
    raw_resps: list[str] = []
    if isinstance(rec, dict):
        raw_resps = rec.get("responsibility_evidence", []) or []
    else:
        raw_resps = getattr(rec, "responsibility_evidence", []) or []
    raw_resps = [r for r in raw_resps if _is_valid_responsibility_line(r)]

    verified_model_resps: list[str] = []
    for resp in raw_resps:
        r_norm = _normalize_text_for_matching(resp)
        words = r_norm.split()
        snippet = " ".join(words[:6]) if len(words) >= 4 else r_norm
        if snippet and snippet in block.responsibility_normalized:
            verified_model_resps.append(resp)

    has_model_resps = len(raw_resps) > 0
    has_verified_model_resps = len(verified_model_resps) > 0

    local_resps = [r for r in block.responsibilities if _is_valid_responsibility_line(r)]
    has_block_resps = len(local_resps) > 0 and any(
        _RESPONSIBILITY_ACTION_START_RE.match(r) or len(r.split()) >= 5
        for r in local_resps
    )

    # Distinguish model responsibility verification from local block presence
    if has_model_resps:
        corroborated_resps = has_verified_model_resps
    else:
        corroborated_resps = has_block_resps

    # Verification requirements:
    # Rule 1: A record MUST have at least one verified entity (title or employer).
    # Date-only or responsibility-only records without verified identity are strictly rejected.
    if not title_verified and not emp_verified:
        return None

    # Rule 2: Single-entity records (only title or only employer) require corroborating evidence:
    # either verified date range or corroborated responsibilities.
    if not (title_verified and emp_verified) and not (date_verified or corroborated_resps):
        return None

    # 5. Format canonical evidence string using ONLY verified entities and canonical date
    verified_entities: list[str] = []
    if title_verified:
        verified_entities.append(verified_title)
    if emp_verified:
        verified_entities.append(verified_emp)

    evidence_parts = list(verified_entities)
    if final_date:
        evidence_parts.append(final_date)
    canonical_evidence = ", ".join(evidence_parts)

    # 6. Reject cross-contamination with Projects, Skills, or Education noise
    if sections:
        if _is_from_projects_or_skills(canonical_evidence, sections, project_names or set()):
            return None

    if not _is_genuine_experience_evidence(
        canonical_evidence,
        has_responsibilities=corroborated_resps,
        has_verified_entities=title_verified and emp_verified,
    ):
        return None

    # 7. Update verified fields on record
    _set("block_id", block.block_id)
    _set("job_title", final_title)
    _set("employer", final_emp)
    _set("dates", final_date)
    _set("title_evidence", verified_title if title_verified else "")
    _set(
        "employer_evidence",
        block.parent_employer_evidence
        if emp_source == "parent_employer" and block.parent_employer_evidence
        else (verified_emp if emp_verified else ""),
    )
    _set("date_evidence", final_date)
    _set("is_current", _is_current_from_verified_date(final_date) if date_verified else None)
    _set("responsibility_evidence", verified_model_resps if has_model_resps else local_resps)
    _set("is_title_verified", title_verified)
    _set("is_employer_verified", emp_verified)
    _set("is_date_verified", date_verified)
    _set("is_verified", True)
    _set("canonical_evidence", canonical_evidence)

    return canonical_evidence


def _extract_entities_from_block_headers(block: EmploymentCandidateBlock) -> tuple[str, str]:
    """Deterministically derive candidate title and employer from block headers and parent employer."""
    title, local_emp, _ = _extract_local_header_entities(block.headers)
    employer = local_emp or block.parent_employer
    return title, employer


def _build_local_candidate_record(block: EmploymentCandidateBlock) -> dict:
    """Build an unverified local employment record from a candidate block preserving block identity."""
    title, employer = _extract_entities_from_block_headers(block)
    return {
        "block_id": block.block_id,
        "job_title": title,
        "employer": employer,
        "start_date": "",
        "end_date": "",
        "dates": block.date_str,
        "is_current": None,
        "title_evidence": title,
        "employer_evidence": employer,
        "date_evidence": block.date_str,
        "responsibility_evidence": block.responsibilities,
        "is_verified": False,
        "is_title_verified": False,
        "is_employer_verified": False,
        "is_date_verified": False,
        "canonical_evidence": "",
    }


def _validate_employment_block(
    block: EmploymentBlock,
    sections: dict[str, list[str]] | None = None,
    project_names: set[str] | None = None,
) -> str | None:
    """Validate an EmploymentCandidateBlock using _verify_candidate_block_record."""
    local_rec = _build_local_candidate_record(block)
    return _verify_candidate_block_record(local_rec, block, sections=sections, project_names=project_names)


def extract_employment_candidate_blocks(
    sections: dict[str, list[str]],
    text: str = "",
    include_undated: bool = False,
) -> list[EmploymentCandidateBlock]:
    """Discover primary employment blocks and safely recover genuine employment from secondary sections.

    Preserves exact global document order and line provenance. Secondary blocks (from projects, skills,
    summary) are admitted only if:
    1. They are not academic degrees or education timelines.
    2. They possess a valid date anchor.
    3. They possess a grounded corporate employer context within their own section/headers (never inherited
       across unrelated section boundaries).
    4. They do not duplicate existing blocks (checked against dates, titles, employers, and duties).
    Undated blocks are opt-in and limited to the primary employment sections.
    """
    provenance: dict[str, list[tuple[int, str]]] = {}
    if text:
        _, provenance = _parse_resume_sections_with_provenance(text)

    primary_blocks: dict[str, list[EmploymentCandidateBlock]] = {
        "experience": [],
        "internships": [],
    }

    # 1. Primary pass across standard employment sections
    for sec in ('experience', 'internships'):
        raw_lines = sections.get(sec, [])
        if raw_lines:
            line_indices = [idx for idx, _ in provenance.get(sec, [])] if provenance else None
            primary_blocks[sec].extend(
                _split_employment_blocks(
                    raw_lines,
                    global_line_indices=line_indices,
                    include_undated=include_undated,
                )
            )

    candidate_blocks = _dedupe_primary_employment_blocks(
        primary_blocks["experience"],
        primary_blocks["internships"],
    )

    # 2. Controlled recovery pass across permissible secondary sections
    recovered_blocks: list[EmploymentCandidateBlock] = []
    for sec in ('projects', 'skills', 'summary'):
        raw_lines = sections.get(sec, [])
        if not raw_lines:
            continue
        line_indices = [idx for idx, _ in provenance.get(sec, [])] if provenance else None
        sec_blocks = _split_employment_blocks(raw_lines, global_line_indices=line_indices)
        for b in sec_blocks:
            # Multi-signal gating:
            # A. Exclude academic degree and education entries
            if _DEGREE_HINT_RE.search(b.header_text) or _EDUCATION_NOISE_RE.search(b.header_text):
                continue
            # B. Must possess a valid date anchor
            if not b.date_str:
                continue

            # C. Crucial boundary protection: Recovered blocks MUST have an explicit employer context
            # grounded in their own headers or same-section parent employer. They NEVER inherit from
            # an unrelated previous section.
            t_b, e_b, _ = _extract_local_header_entities(b.headers)
            has_grounded_employer = bool(e_b or b.parent_employer)
            if not has_grounded_employer:
                continue

            # D. Multi-attribute duplicate prevention:
            # Do not automatically discard candidates with empty or ambiguous responsibilities.
            # Only discard when there is strong evidence the candidate is a repeated representation
            # of the same role. Preserve ambiguous candidates for canonical verification.
            is_dup = False
            for existing in candidate_blocks + recovered_blocks:
                d_match, _ = _dates_match(b.date_str, existing.date_str)
                if not d_match:
                    continue
                t_ex, e_ex, _ = _extract_local_header_entities(existing.headers)
                eff_e_ex = (e_ex or existing.parent_employer).strip().lower()
                eff_e_b = (e_b or b.parent_employer).strip().lower()

                # If employers exist and differ -> Concurrent jobs at different employers (preserve both)
                if eff_e_b and eff_e_ex and eff_e_b != eff_e_ex:
                    continue
                # If titles exist and differ -> Different roles at same company (preserve both)
                if t_b and t_ex and t_b.strip().lower() != t_ex.strip().lower():
                    continue

                # Require strong matching evidence to consider as a repeated representation:
                has_matching_employer = bool(eff_e_b and eff_e_ex and eff_e_b == eff_e_ex)
                has_matching_title = bool(t_b and t_ex and t_b.strip().lower() == t_ex.strip().lower())
                if not (has_matching_employer and has_matching_title):
                    # Incomplete or ambiguous entity match -> Preserve for canonical verification
                    continue

                # Case 1: Exact global source-line overlap -> identical source representation
                if b.start_line_idx != -1 and existing.start_line_idx != -1:
                    overlap_lines = max(0, min(b.end_line_idx, existing.end_line_idx) - max(b.start_line_idx, existing.start_line_idx) + 1)
                    if overlap_lines > 0:
                        is_dup = True
                        break

                # Case 2: High responsibility similarity between candidates
                resps_b = set(" ".join(b.responsibilities).lower().split())
                resps_ex = set(" ".join(existing.responsibilities).lower().split())
                if resps_b and resps_ex:
                    overlap = len(resps_b & resps_ex) / max(len(resps_b | resps_ex), 1)
                    if overlap >= 0.65:
                        is_dup = True
                        break
                    else:
                        # Distinct assignments/duties -> Preserve both
                        continue

                # Case 3: Both have empty responsibilities and identical verbatim headers
                b_raw_head = " ".join(b.headers).strip().lower()
                ex_raw_head = " ".join(existing.headers).strip().lower()
                if not resps_b and not resps_ex and b_raw_head == ex_raw_head:
                    is_dup = True
                    break

            if not is_dup:
                recovered_blocks.append(b)

    # 3. Merge primary and recovered blocks
    all_blocks = candidate_blocks + recovered_blocks
    if provenance:
        # Sort by exact global document line order
        all_blocks.sort(key=lambda blk: blk.start_line_idx)
    # If provenance is unavailable, preserve deterministic section insertion order
    for idx, blk in enumerate(all_blocks):
        blk.block_id = f"emp_block_{idx}"

    return all_blocks


def _dedupe_primary_employment_blocks(
    experience_blocks: list[EmploymentCandidateBlock],
    internship_blocks: list[EmploymentCandidateBlock],
) -> list[EmploymentCandidateBlock]:
    """Drop Internship blocks only when they clearly duplicate a role in Experience."""
    filtered_internships: list[EmploymentCandidateBlock] = []
    for internship in internship_blocks:
        title, local_employer, _ = _extract_local_header_entities(internship.headers)
        title_key = _canonicalize_title_for_matching(title)
        employer_key = _normalize_text_for_matching(local_employer or internship.parent_employer)
        dates = internship.date_str.strip()
        responsibilities = {
            _normalize_text_for_matching(line)
            for line in internship.responsibilities
            if len(_normalize_text_for_matching(line).split()) >= 4
        }

        duplicate = False
        if title_key and employer_key:
            for experience in experience_blocks:
                experience_title, experience_local_employer, _ = _extract_local_header_entities(experience.headers)
                if (
                    title_key != _canonicalize_title_for_matching(experience_title)
                    or employer_key != _normalize_text_for_matching(
                        experience_local_employer or experience.parent_employer
                    )
                ):
                    continue

                experience_dates = experience.date_str.strip()
                if dates and experience_dates:
                    same_dates, _ = _dates_match(dates, experience_dates, allow_missing_candidate=False)
                    reverse_dates, _ = _dates_match(experience_dates, dates, allow_missing_candidate=False)
                    duplicate = same_dates or reverse_dates
                else:
                    experience_responsibilities = {
                        _normalize_text_for_matching(line)
                        for line in experience.responsibilities
                        if len(_normalize_text_for_matching(line).split()) >= 4
                    }
                    duplicate = bool(responsibilities & experience_responsibilities)
                if duplicate:
                    break

        if not duplicate:
            filtered_internships.append(internship)
    return experience_blocks + filtered_internships


def _extract_employment_records_locally(sections: dict[str, list[str]], text: str = "") -> list[dict]:
    """Extract verified structured employment records deterministically using candidate blocks."""
    records: list[dict] = []
    blocks = extract_employment_candidate_blocks(sections, text=text, include_undated=True)
    for block in blocks:
        local_rec = _build_local_candidate_record(block)
        canonical = _verify_candidate_block_record(local_rec, block, sections=sections)
        if canonical:
            records.append(local_rec)
    return records


def _extract_experience_evidence(sections: dict[str, list[str]], text: str = "") -> list[str]:
    """Collect substantive employment/internship evidence entries via structured block extraction."""
    evidence: list[str] = []
    blocks = extract_employment_candidate_blocks(sections, text=text, include_undated=True)
    for block in blocks:
        canonical = _validate_employment_block(block, sections=sections)
        if canonical and canonical not in evidence:
            evidence.append(canonical)

    # Fallback check for any standalone entries (e.g., undated internships with organization)
    if not blocks:
        for sec in ('experience', 'internships'):
            for line in sections.get(sec, []):
                cleaned = _strip_bullet_prefix(line).strip()
                if _is_genuine_experience_evidence(cleaned):
                    evidence.append(cleaned)

    return _dedupe_preserve_order(evidence)[:10]


_INTERNSHIP_TITLE_RE = re.compile(
    r'\b(?:intern|internship|trainee|apprentice|apprenticeship|co-?op)\b',
    re.IGNORECASE,
)
_VOLUNTEER_TITLE_RE = re.compile(r'\bvolunteer(?:ing)?\b', re.IGNORECASE)


def _determine_candidate_category(
    has_experience: bool,
    graduation_year: int | None = None,
    now_year: int | None = None,
    has_completion: bool = False,
    is_pursuing: bool = False,
    has_degree_hint: bool = False,
    fallback_category: str = "",
    has_full_time_experience: bool | None = None,
    has_internship_experience: bool = False,
) -> str:
    """Consistently determine candidate category: 'Experienced', 'Internship Experienced', or 'Fresher'."""
    has_ft = has_experience if has_full_time_experience is None else has_full_time_experience
    if has_ft:
        return "Experienced"
    if has_internship_experience:
        return "Internship Experienced"
    return "Fresher"


def classify_candidate(
    sections: dict[str, list[str]],
    current_year: int | None = None,
    text: str = "",
) -> tuple[str, int | None, list[str]]:
    """Classify candidate as 'Fresher', 'Internship Experienced', or 'Experienced'."""
    now_year = current_year if current_year is not None else datetime.now().year
    graduation_year, is_pursuing = _extract_graduation_year(sections)
    employment_records = _extract_employment_records_locally(sections, text=text)
    experience_evidence = [
        rec["canonical_evidence"]
        for rec in employment_records
        if rec.get("canonical_evidence")
    ] or _extract_experience_evidence(sections, text=text)

    has_full_time_experience = any(
        isinstance(rec.get("employer"), str) and rec["employer"].strip()
        and isinstance(rec.get("job_title"), str) and rec["job_title"].strip()
        and not _INTERNSHIP_TITLE_RE.search(rec["job_title"])
        and not _VOLUNTEER_TITLE_RE.search(rec["job_title"])
        for rec in employment_records
    )
    has_internship_experience = any(
        isinstance(rec.get("employer"), str) and rec["employer"].strip()
        and isinstance(rec.get("job_title"), str) and rec["job_title"].strip()
        and _INTERNSHIP_TITLE_RE.search(rec["job_title"])
        and not _VOLUNTEER_TITLE_RE.search(rec["job_title"])
        for rec in employment_records
    )

    edu_text = "\n".join(sections.get('education', []))
    has_completion_evidence = bool(_DEGREE_COMPLETED_RE.search(edu_text)) and not is_pursuing
    has_degree_hint = bool(_DEGREE_HINT_RE.search(edu_text))

    category = _determine_candidate_category(
        has_experience=has_full_time_experience,
        graduation_year=graduation_year,
        now_year=now_year,
        has_completion=has_completion_evidence,
        is_pursuing=is_pursuing,
        has_degree_hint=has_degree_hint,
        has_full_time_experience=has_full_time_experience,
        has_internship_experience=has_internship_experience,
    )

    return category, graduation_year, experience_evidence


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


_CANONICAL_SKILL_MAP: dict[str, str] = {s.lower(): s for s in _KNOWN_TECH_SKILLS} | _SKILL_ALIASES


def _skill_canonical_key(skill: str, known_acronyms: set[str] | None = None) -> str:
    """Generate a general semantic equivalence key for technology and skill deduplication."""
    cleaned = skill.strip()
    if not cleaned:
        return ""

    # 1. Check parenthetical acronyms: 'Expanded Name (ACRONYM)' or 'ACRONYM (Expanded Name)'
    m = re.match(r'^(.*?)\s*\((.*?)\)\s*$', cleaned)
    if m:
        p1, p2 = m.group(1).strip(), m.group(2).strip()
        words1 = [w for w in re.split(r'[\s-]+', p1) if w and w[0].isalpha()]
        acronym1 = ''.join(w[0] for w in words1).lower()
        if acronym1 and p2.lower().replace('.', '') == acronym1:
            return acronym1
        words2 = [w for w in re.split(r'[\s-]+', p2) if w and w[0].isalpha()]
        acronym2 = ''.join(w[0] for w in words2).lower()
        if acronym2 and p1.lower().replace('.', '') == acronym2:
            return acronym2
        cleaned = p1

    # 2. Check multi-word phrase whose initials form an acronym matching context or standard acronyms
    words = [w for w in re.split(r'[\s-]+', cleaned) if w and w[0].isalpha()]
    if 2 <= len(words) <= 5:
        acronym = ''.join(w[0].lower() for w in words)
        standard_acronyms = {'nlp', 'oop', 'ai', 'ml', 'dl', 'cnn', 'rnn', 'gan', 'llm', 'ci/cd', 'cicd', 'vbs', 'rag', 'api', 'sdk'}
        if (known_acronyms and acronym in known_acronyms) or acronym in standard_acronyms:
            return acronym

    # If the token is a pure acronym (all uppercase letters, e.g. VBS, AWS, SQL, CSS):
    # never strip the trailing letter as a plural!
    if cleaned.isupper() and cleaned.isalpha():
        return cleaned.lower()

    k = cleaned.lower()
    # 3. Handle React.js / ReactJS -> react without stripping .js from canonical names like Node.js or Express.js
    if re.search(r'^react(?:\.js|js)$', k):
        return 'react'
    # Unify Transformer variants so cross-section merges do not emit duplicates
    if k in {'transformer', 'transformers', 'transformer model', 'transformer models'}:
        return 'transformer'

    # 4. Safe singularization of standard English plural forms (-ies, -es, -s)
    # Protected technical terms that naturally end in 's' and must never be stripped:
    _PROTECTED_S_TERMS = {
        'css', 'redis', 'postgres', 'express', 'kubernetes', 'k8s', 'analytics', 'statistics',
        'devops', 'spring', 'jenkins', 'pandas', 'faiss', 'sqlite', 'aws', 'ios',
        'c#', 'c++', 'r', 'c', 'js', 'ts', 'nextjs', 'nodejs', 'expressjs', 'vuejs',
    }
    if k not in _PROTECTED_S_TERMS and not k.endswith('.js') and not k.endswith('js'):
        # Rule 4a: -ies -> -y (e.g. policies -> policy, technologies -> technology)
        if len(k) > 5 and k.endswith('ies') and not k.endswith('eies'):
            k = k[:-3] + 'y'
        # Rule 4b: -es after s, sh, ch, x, z (e.g. switches -> switch, processes -> process)
        elif len(k) > 5 and k.endswith('es') and any(k[:-2].endswith(ending) for ending in ('s', 'sh', 'ch', 'x', 'z')):
            k = k[:-2]
        # Rule 4c: regular plural 's' (e.g. clients -> client, servers -> server, apis -> api, oops -> oop)
        elif (
            len(k) >= 3
            and k.endswith('s')
            and not k.endswith(('ss', 'is', 'us', 'as', 'os', 'cs'))
        ):
            k = k[:-1]

    # 5. Normalize separators (spaces, hyphens, dots, underscores), preserving + and # for C++, C#
    k = re.sub(r'[^\w+#]', '', k)
    return k


def _dedupe_skills(items: list[str]) -> list[str]:
    """Deduplicate equivalent skills and canonicalize variants while preserving order."""
    if not items:
        return []

    # Pre-gather short uppercase acronym candidates from items to support acronym equivalence
    known_acronyms: set[str] = set()
    for raw in items:
        cleaned = raw.strip(' •◦▪\t').rstrip('.')
        if 2 <= len(cleaned) <= 6 and cleaned.isupper() and cleaned.isalpha():
            known_acronyms.add(cleaned.lower())

    index_by_key: dict[str, int] = {}
    result: list[str] = []
    for raw in items:
        cleaned = raw.strip(' •◦▪\t').rstrip('.')
        if not cleaned:
            continue
        norm = _normalize_skill(cleaned)
        key = _skill_canonical_key(norm, known_acronyms=known_acronyms)
        if not key:
            continue
        if key not in index_by_key:
            index_by_key[key] = len(result)
            if key == 'transformer' and norm.lower() in {'transformer model', 'transformer models'}:
                result.append('Transformer models')
            else:
                result.append(norm)
        else:
            idx = index_by_key[key]
            existing = result[idx]
            # Preference 1: prefer expanded form with acronym (e.g. 'Natural Language Processing (NLP)')
            if '(' in norm and ')' in norm and '(' not in existing:
                result[idx] = norm
            elif key == 'transformer' and norm.lower() in {'transformer model', 'transformer models'}:
                result[idx] = 'Transformer models'
            elif len(norm) > len(existing) and norm.lower().startswith(existing.lower()):
                result[idx] = norm
            elif len(norm) > len(existing) and existing.isupper():
                result[idx] = f"{norm} ({existing})"
            elif len(existing) > len(norm) and norm.isupper() and '(' not in existing:
                result[idx] = f"{existing} ({norm})"
            elif existing.islower() and not norm.islower():
                result[idx] = norm

    # Subsumption: If a multi-word specific tool/skill contains a standalone single word,
    # subsume the standalone word if it is contained as a component token.
    multi_word_skills = [s for s in result if len(s.split()) >= 2]
    if multi_word_skills:
        filtered_result: list[str] = []
        for s in result:
            words = s.split()
            if len(words) == 1 and _GENERIC_NON_SKILL_WORDS_RE.match(s):
                s_lower = s.lower()
                subsumed = any(re.search(r'\b' + re.escape(s_lower) + r'\b', mw.lower()) for mw in multi_word_skills)
                if subsumed:
                    continue
            filtered_result.append(s)
        result = filtered_result

    return result


_PROGRAMMING_LANGUAGES_LOWER: set[str] = {
    'python', 'java', 'c', 'c++', 'c#', 'javascript', 'typescript', 'go', 'golang',
    'ruby', 'php', 'swift', 'kotlin', 'scala', 'r', 'rust', 'sql', 'dart', 'perl',
    'bash', 'shell', 'matlab', 'objective-c', 'groovy', 'lua', 'haskell',
    'elixir', 'clojure', 'zig', 'mojo',
}

_FRAMEWORKS_AND_LIBRARIES_LOWER: set[str] = {
    'react', 'react.js', 'reactjs', 'angular', 'vue', 'vue.js', 'vuejs',
    'next.js', 'nextjs', 'nuxt.js', 'svelte', 'django', 'flask', 'fastapi',
    'spring', 'spring boot', 'express', 'express.js', 'expressjs',
    'node.js', 'nodejs', 'ruby on rails', 'rails', 'laravel', 'asp.net', '.net', 'dotnet',
    'tensorflow', 'pytorch', 'keras', 'scikit-learn', 'sklearn', 'pandas', 'numpy', 'scipy',
    'matplotlib', 'seaborn', 'opencv', 'xgboost', 'lightgbm', 'hugging face', 'langchain',
    'nltk', 'spacy', 'tailwind css', 'tailwindcss', 'bootstrap', 'jquery', 'redux',
    'prisma', 'mongoose', 'sqlalchemy', 'pytest', 'jest', 'selenium', 'playwright',
    'flutter', 'react native', 'srcnn',
}


_TOOLS_AND_PLATFORMS_LOWER: set[str] = {
    'power bi', 'powerbi', 'tableau', 'looker', 'ms excel', 'excel',
    'aws', 'azure', 'gcp', 'firebase', 'supabase',
    'docker', 'kubernetes', 'terraform', 'jenkins', 'github actions', 'gitlab ci',
    'circleci', 'argocd', 'sonarqube', 'sonarcloud', 'git', 'linux', 'nginx',
    'postgresql', 'mysql', 'sqlite', 'mongodb', 'redis', 'elasticsearch',
    'dynamodb', 'oracle', 'cassandra', 'kafka', 'rabbitmq', 'celery',
    'spark', 'hadoop', 'airflow', 'faiss', 'chromadb', 'pinecone',
    'uipath', 'uipath rpa', 'claude', 'chatgpt', 'graphql', 'rest', 'grpc',
}
_TOOL_PREFIXES_LOWER: tuple[str, ...] = (
    'aws ', 'amazon ', 'azure ', 'gcp ', 'google cloud ', 'uipath ',
)


def _classify_skill_priority(skill: str) -> int:
    """Return category priority: 1=Language, 2=Framework/Library/Core Tool, 3=Other Skill/Concept."""
    s = skill.strip().lower()
    base = re.sub(r'\s*\([^)]*\)$', '', s).strip()
    candidates = (s, base) if base and base != s else (s,)
    if any(c in _PROGRAMMING_LANGUAGES_LOWER for c in candidates):
        return 1
    if any(
        c in _FRAMEWORKS_AND_LIBRARIES_LOWER
        or c in _TOOLS_AND_PLATFORMS_LOWER
        or c.startswith(_TOOL_PREFIXES_LOWER)
        for c in candidates
    ):
        return 2
    return 3


def _count_skill_mentions(skill: str, text_blob: str) -> int:
    """Count boundary-aware mentions of a skill in a text blob."""
    if not skill or not text_blob:
        return 0
    clean = skill.strip()
    m = re.match(r'^(.*?)\s*\((.*?)\)\s*$', clean)
    if m:
        p1, p2 = m.group(1).strip(), m.group(2).strip()
        return max(_count_skill_mentions(p1, text_blob), _count_skill_mentions(p2, text_blob))
    words = clean.split()
    if not words:
        return 0
    pattern = (
        r'(?<![A-Za-z0-9_+#.-])'
        + r'\s+'.join(re.escape(w) for w in words)
        + r'(?![A-Za-z0-9_+#]|\.(?=[A-Za-z0-9]))'
    )
    return len(re.findall(pattern, text_blob, re.IGNORECASE))


def _select_top_five_skills(
    skills: list[str],
    sections: dict[str, list[str]] | None = None,
    projects: list[dict] | None = None,
    employment_records: list[dict] | None = None,
) -> list[str]:
    """Select up to 5 top skills using strict category priority and evidence-weighted scoring."""
    deduped = _dedupe_skills([s for s in skills if isinstance(s, str) and s.strip()])
    if not deduped:
        return []

    sections = sections or {}
    # Build deduplicated per-section text pools without double-counting structured records
    # against the same raw section lines.
    raw_exp_lines = list(sections.get('experience', []) or []) + list(sections.get('internships', []) or [])
    if not raw_exp_lines and employment_records:
        raw_exp_lines = [
            resp
            for rec in employment_records
            for resp in (rec.get('responsibility_evidence') or [])
            if isinstance(resp, str)
        ]
    exp_lines = _dedupe_preserve_order(raw_exp_lines)

    raw_proj_lines = list(sections.get('projects', []) or [])
    if not raw_proj_lines and projects:
        raw_proj_lines = [
            line
            for p in projects
            for line in (
                [p.get('description', '')]
                + list(p.get('technologies') or [])
                + list(p.get('models_or_algorithms') or [])
                + list(p.get('features_or_contributions') or [])
            )
            if isinstance(line, str) and line.strip()
        ]
    proj_lines = _dedupe_preserve_order(raw_proj_lines)
    skills_lines = _dedupe_preserve_order(list(sections.get('skills', []) or []))
    summary_lines = _dedupe_preserve_order(list(sections.get('summary', []) or []))

    section_pools: list[tuple[str, int, str]] = [
        ('experience', 5, '\n'.join(exp_lines)),
        ('projects', 4, '\n'.join(proj_lines)),
        ('skills', 3, '\n'.join(skills_lines)),
        ('summary', 2, '\n'.join(summary_lines)),
    ]

    _KNOWN_SPECIALIZATION_QUALIFIERS = {
        'dax', 'power query', 'mysql', 'postgresql', 'postgres', 'sqlite',
        'tsql', 't-sql', 'pl/sql', 'plsql', 'oracle', 'nlp', 'llm', 'llms', 'rag',
    }

    def _strongest_base_key(skill: str) -> str:
        s = skill.strip()
        m = re.match(r'^(.+?)\s*\(([^()]+)\)\s*$', s)
        if m:
            base, qual = m.group(1).strip(), m.group(2).strip()
            base_l, qual_l = base.lower(), qual.lower()
            is_known_base = base_l in _TECH_SKILLS_LOWER or _classify_skill_priority(base) in (1, 2)
            is_known_qual = qual_l in _TECH_SKILLS_LOWER or qual_l in _KNOWN_SPECIALIZATION_QUALIFIERS
            if is_known_base and is_known_qual:
                return base_l
        return s.lower()

    ranked: list[tuple[int, int, int, str, str]] = []
    for skill in deduped:
        priority = _classify_skill_priority(skill)
        score = 0
        matched_sections = 0
        total_mentions = 0

        for _sec_name, weight, pool_text in section_pools:
            if not pool_text:
                continue
            mentions = _count_skill_mentions(skill, pool_text)
            if mentions > 0:
                score += weight
                matched_sections += 1
                total_mentions += mentions

        if matched_sections >= 2:
            score += 2
        if total_mentions > 1:
            score += min(total_mentions - 1, 3)

        tier = 0 if priority in (1, 2) else 1
        ranked.append((tier, -score, priority, skill.lower(), skill))

    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    selected: list[str] = []
    selected_idx_by_base: dict[str, tuple[int, tuple[int, int, int]]] = {}
    for tier, neg_score, priority, skill_l, skill_text in ranked:
        base_key = _strongest_base_key(skill_text)
        rank_key = (tier, neg_score, priority)
        if base_key in selected_idx_by_base:
            prev_idx, prev_rank = selected_idx_by_base[base_key]
            if rank_key == prev_rank and base_key != skill_l and selected[prev_idx].lower() == base_key:
                selected[prev_idx] = skill_text
            continue
        selected_idx_by_base[base_key] = (len(selected), rank_key)
        selected.append(skill_text)
        if len(selected) >= 5:
            break
    return selected


def _is_grounded_in_text(item: str, text: str) -> bool:
    """Check if an entity or technology is grounded in the provided source text respecting token boundaries."""
    if not item or not text:
        return False
    m = re.match(r'^(.*?)\s*\((.*?)\)\s*$', item)
    if m:
        p1, p2 = m.group(1).strip(), m.group(2).strip()
        if _is_grounded_in_text(p1, text) or _is_grounded_in_text(p2, text):
            return True
    clean_item = item.strip()
    words = clean_item.split()
    if not words:
        return False
    # Exact boundary-aware match for single words and multi-word phrases.
    # Lookbehind: (?<![A-Za-z0-9_+#.-]) prevents 'NET' matching '.NET' and 'C' matching 'C++' or 'C#'.
    # Lookahead: (?![A-Za-z0-9_+#]|\.(?=[A-Za-z0-9])) prevents 'Node' matching 'Node.js' and 'C' matching 'C++' or 'C#',
    # while permitting a trailing sentence period (e.g. 'Node.js.' at sentence end).
    pattern = r'(?<![A-Za-z0-9_+#.-])' + r'\s+'.join(re.escape(w) for w in words) + r'(?![A-Za-z0-9_+#]|\.(?=[A-Za-z0-9]))'
    if re.search(pattern, text, re.IGNORECASE):
        return True
    if clean_item.lower().endswith('.js'):
        base = clean_item[:-3]
        if re.search(r'(?<![A-Za-z0-9_+#.-])' + re.escape(base) + r'(?![A-Za-z0-9_+#]|\.(?=[A-Za-z0-9]))', text, re.IGNORECASE):
            return True
    # Word-initial acronym check (e.g. text has 'Natural Language Processing', item is 'NLP')
    text_words = [w for w in re.split(r'[\s-]+', text) if w and w[0].isalpha()]
    if len(clean_item) >= 2 and clean_item.isupper():
        letters = clean_item.lower()
        for idx in range(len(text_words) - len(letters) + 1):
            if ''.join(w[0].lower() for w in text_words[idx:idx + len(letters)]) == letters:
                return True
    return False


_NON_SKILL_CONNECTORS = {
    'and', 'or', 'of', 'for', 'in', 'to', 'the', 'a', 'an', 'with', 'on', 'at', 'by', '&', '/',
    'this', 'that', 'these', 'those', 'my', 'our', 'its', 'their',
}


def _is_non_skill_word(w: str) -> bool:
    """Return True if a single word belongs to non-skill operational, organizational, or generic categories."""
    if not w or w.lower() in _NON_SKILL_CONNECTORS:
        return True
    return bool(
        _ORG_ENTITY_RE.match(w)
        or _WORKPLACE_DUTY_OR_ACTION_RE.match(w)
        or _GENERIC_NON_SKILL_WORDS_RE.match(w)
        or _STANDALONE_JOB_TITLE_RE.match(w)
        or _RESPONSIBILITY_ACTION_START_RE.match(w)
        or _SOFT_SKILL_RE.match(w)
    )


def _is_pure_non_skill_phrase(phrase: str) -> bool:
    """Return True if every content word in a candidate phrase is a non-skill token."""
    words = [w for w in re.split(r'[\s/&,-]+', phrase) if w]
    if not words:
        return True
    return all(_is_non_skill_word(w) for w in words)


# Legitimate professional competencies and domain skills that must be preserved
_VALID_COMPETENCY_PHRASE_RE = re.compile(
    r'^(?:'
    r'distributed\s+systems|'
    r'software\s+development|'
    r'technical\s+documentation|'
    r'(?:project|time|risk|incident|change|product|configuration|release)\s+management|'
    r'(?:strategic|sprint|capacity)\s+planning|'
    r'(?:system|database|network|cloud|linux|windows)\s+administration|'
    r'(?:network|cyber|information|cloud|application)\s+security|'
    r'(?:quality|software)\s+(?:assurance|control)|'
    r'(?:data|business|systems?|financial|risk)\s+analysis|'
    r'(?:data|cloud|enterprise|solution|software)\s+architecture|'
    r'(?:technical|scientific|content|copy)\s+writing|'
    r'(?:video|audio|photo|image|film|sound)\s+(?:editing|production|processing|engineering)|'
    r'(?:mechanical|electrical|electronic|civil|chemical|industrial|structural)\s+(?:engineering|design|repairs?|maintenance|analysis|drafting)|'
    r'(?:continuous\s+integration|continuous\s+deployment|ci\s*/\s*cd)|'
    r'(?:agile|scrum|kanban|waterfall|lean)\s*(?:methodolog(?:y|ies)|frameworks?)?'
    r')$',
    re.IGNORECASE,
)


def _is_generic_skill_phrase(skill: str) -> bool:
    """True when every word is a generic/duty/stopword rather than a technology."""
    words = [w for w in re.split(r'[\s/\-]+', skill.strip().lower()) if w]
    if not words:
        return False
    return all(
        _GENERIC_NON_SKILL_WORDS_RE.match(w)
        or _WORKPLACE_DUTY_OR_ACTION_RE.match(w)
        or _DUTY_ACTION_CLAUSE_RE.match(w)
        for w in words
    )


_TRAILING_INCOMPLETE_MODIFIER_RE = re.compile(
    r'^(?:super|ultra|hyper|mega|mini|semi|multi|auto|sub|inter|intra)$',
    re.IGNORECASE,
)


def _is_valid_technical_skill(
    skill: str,
    resume_text: str = "",
    sections: dict[str, list[str]] | None = None,
) -> bool:
    """Validate whether an extracted skill represents a genuine technical or professional capability."""
    cleaned = skill.strip()
    if not cleaned or len(cleaned) < 1 or len(cleaned) > 80:
        return False
    if cleaned.lower() == "new york" or _LOCATION_LINE_RE.match(cleaned):
        return False
    # Reject academic marks, percentages, grades, CGPA, rank
    if _ACADEMIC_SCORE_OR_GRADE_RE.search(cleaned):
        return False
    # Reject degrees, institutions, and academic noise
    if _DEGREE_HINT_RE.search(cleaned) or _EDUCATION_NOISE_RE.search(cleaned) or _INSTITUTION_RE.search(cleaned):
        return False
    if _YEAR_RANGE_RE.search(cleaned) or re.match(r'^(?:19\d{2}|20[0-3]\d)$', cleaned):
        return False
    # If phrase matches a known legitimate professional competency, preserve it immediately
    if _VALID_COMPETENCY_PHRASE_RE.match(cleaned):
        if resume_text and not _is_grounded_in_text(cleaned, resume_text):
            return False
        return True
    # Reject soft skills, interpersonal qualities (e.g. communication, teamwork, quick learner)
    if _SOFT_SKILL_RE.search(cleaned):
        return False
    # Reject natural spoken languages
    if _SPOKEN_LANGUAGE_RE.match(cleaned):
        return False
    # Reject phrases where all component words are non-skill entities, duties, or generic terms
    # (e.g. 'client support', 'shipping and receiving', 'policies and processes')
    if _is_pure_non_skill_phrase(cleaned):
        return False
    # Reject standalone job titles and occupational roles (e.g. Senior Software Engineer, Architect)
    if _STANDALONE_JOB_TITLE_RE.match(cleaned):
        return False
    # Reject resume section headings and metadata labels
    if cleaned.lower() in _ALL_SECTION_HEADERS_LOWER:
        return False
    # Reject duty clauses starting with responsibility action verbs (e.g. "managed daily shipments", "responsible for client support")
    if _DUTY_ACTION_CLAUSE_RE.match(cleaned):
        return False
    # Reject corporate entities / client references
    if _ORG_ENTITY_RE.match(cleaned):
        return False
    # Reject action verbs, operational duties, and responsibility tasks
    if _WORKPLACE_DUTY_OR_ACTION_RE.match(cleaned):
        return False
    # Reject broad non-skill generic words / uninformative abstract terms
    if _GENERIC_NON_SKILL_WORDS_RE.match(cleaned):
        return False
    if _is_generic_skill_phrase(cleaned):
        return False
    # Reject overly long descriptive clauses (e.g. > 6 words)
    words = cleaned.split()
    if len(words) > 6:
        return False
    # Reject incomplete multi-word phrases ending in a bare prefix/modifier (e.g. "Image Super")
    if len(words) >= 2 and cleaned.lower() not in _TECH_SKILLS_LOWER and _TRAILING_INCOMPLETE_MODIFIER_RE.match(words[-1]):
        return False
    # Reject action phrases starting with known responsibility starters
    first_word = words[0].lower()
    if _RESPONSIBILITY_ACTION_START_RE.match(first_word):
        return False
    # Reject narrative duty clauses containing workplace prepositional adjuncts
    if _DUTY_CLAUSE_PREP_RE.search(cleaned):
        return False
    # Contextual check: reject multi-word phrases that function as the opening action predicate of an experience bullet
    # (e.g. "• Installed security cameras across three campuses" -> "installed security cameras" is the predicate)
    exp_source_lines = (sections.get('experience', []) + sections.get('internships', [])) if sections else []
    if not exp_source_lines and resume_text:
        exp_source_lines = [ln for ln in resume_text.splitlines() if ln.strip().startswith(('•', '◦', '▪', '*', '-', '⁃'))]
    skills_text = " ".join(sections.get('skills', [])) if sections else ""
    listed_as_skill = bool(skills_text and _is_grounded_in_text(cleaned, skills_text))
    if len(words) > 1 and exp_source_lines and not listed_as_skill:
        for line in exp_source_lines:
            line_clean = line.strip()
            # Bullet/line opener without a colon (a colon indicates a category header like 'Embedded Linux: ...')
            m = re.match(r'^(?:[•◦▪*⁃-]\s*)?' + re.escape(cleaned) + r'\b(?!\s*:)', line_clean, re.IGNORECASE)
            if m:
                remainder = line_clean[m.end():].strip()
                if remainder and not remainder.startswith(('(', '/', '|', ',')):
                    return False
    # Reject education phrases present ONLY in Education section (not corroborated in Skills/Projects/Experience/Summary)
    if sections:
        edu_lines = sections.get('education', [])
        if edu_lines:
            edu_text = " ".join(edu_lines).lower()
            clean_lower = cleaned.lower()
            if len(clean_lower.split()) >= 2 and clean_lower in edu_text:
                non_edu_text = " ".join(
                    line
                    for sec in ('skills', 'projects', 'experience', 'internships', 'summary')
                    for line in sections.get(sec, [])
                )
                in_coursework_line = any(
                    clean_lower in ln.lower()
                    and re.search(r'\b(?:coursework|courses|subjects|electives)\b', ln, re.IGNORECASE)
                    for ln in edu_lines
                )
                if not in_coursework_line and not (non_edu_text and _is_grounded_in_text(cleaned, non_edu_text)):
                    return False
    # Require grounding in resume text if text is provided
    if resume_text and not _is_grounded_in_text(cleaned, resume_text):
        return False
    return True


def _normalize_skill(skill: str) -> str:
    """Normalize common skill aliases and casing without merging distinct technologies."""
    cleaned = _HORIZONTAL_WS_RE.sub(' ', skill).strip(' •◦▪\t').rstrip('.')
    if not cleaned:
        return ''
    m = re.match(r'^(.*?)\s*\((.*?)\)\s*$', cleaned)
    if m:
        p1, p2 = m.group(1).strip(), m.group(2).strip()
        words1 = [w for w in re.split(r'[\s-]+', p1) if w and w[0].isalpha()]
        acronym1 = ''.join(w[0] for w in words1).lower()
        if acronym1 and p2.lower().replace('.', '') == acronym1:
            return f"{p1} ({p2.upper()})"
        words2 = [w for w in re.split(r'[\s-]+', p2) if w and w[0].isalpha()]
        acronym2 = ''.join(w[0] for w in words2).lower()
        if acronym2 and p1.lower().replace('.', '') == acronym2:
            return f"{p2} ({p1.upper()})"
    if re.search(r'^[A-Z]{2,}s$', cleaned):
        cleaned = cleaned[:-1]
    elif cleaned.lower() == 'oops':
        cleaned = 'OOP'
    return _CANONICAL_SKILL_MAP.get(cleaned.lower(), cleaned)


def _unwrap_hyphenated_lines(lines: list[str]) -> list[str]:
    """Join PDF line-wrapped hyphenated words like 'Java-\\nScript' -> 'JavaScript'."""
    unwrapped: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if (
            unwrapped
            and re.search(r'[A-Za-z]-$', unwrapped[-1])
            and re.match(r'^[A-Za-z]', stripped)
        ):
            unwrapped[-1] = unwrapped[-1][:-1] + stripped
        else:
            unwrapped.append(stripped)
    return unwrapped


def _join_skill_lines(skill_lines: list[str]) -> list[str]:
    """Reconstruct logical skill lines across PDF wraps and hyphenation."""
    logical_lines: list[str] = []
    prev_was_header = False
    for raw in skill_lines:
        stripped = raw.strip()
        if not stripped:
            continue
        has_bullet = bool(_BULLET_PREFIX_RE.match(stripped))
        cleaned = _strip_bullet_prefix(stripped)
        if not cleaned:
            continue
        if _STANDALONE_SKILL_CATEGORY_HEADER_RE.match(cleaned):
            prev_was_header = True
            continue
        has_prefix = bool(
            _SKILL_CATEGORY_PREFIX_RE.match(cleaned)
            or _COLONLESS_SKILL_CATEGORY_PREFIX_RE.match(cleaned)
        )
        has_embedded_category = bool(_EMBEDDED_SKILL_CATEGORY_RE.search(cleaned))
        is_boundary = (
            cleaned.lower() in _ALL_SECTION_HEADERS_LOWER
            or bool(_RESPONSIBILITY_ACTION_START_RE.match(cleaned))
            or bool(_DUTY_ACTION_CLAUSE_RE.match(cleaned))
            or (len(cleaned.split()) >= 5 and cleaned.endswith("."))
        )
        if logical_lines and not prev_was_header and not has_bullet and not has_prefix and not has_embedded_category and not is_boundary:
            prev = logical_lines[-1]
            prev_body = _strip_skill_category_prefix(prev)
            prev_tail = re.split(r'[,|;]', prev_body)[-1].strip()
            likely_wrapped_phrase = (
                prev_tail.lower() not in _TECH_SKILLS_LOWER
                and not (prev.rstrip().endswith(')') and prev.count('(') == prev.count(')') and not re.match(r'^[a-z]', cleaned))
                and not _PAREN_TECH_GROUP_RE.match(cleaned)
                and cleaned.count('(') == cleaned.count(')')
                and (
                    bool(re.search(r'[,|;]', prev_body))
                    or bool(re.search(r'[,|;]', cleaned))
                )
                and not _is_education_term(prev_tail)
                and not _is_education_term(cleaned)
            )
            if re.search(r'[A-Za-z]-$', prev) and re.match(r'^[A-Za-z]', cleaned):
                logical_lines[-1] = prev[:-1] + cleaned
            elif (
                re.search(r'(?:[,|;&]|\b(?:and|or))$', prev, re.IGNORECASE)
                or prev.count('(') > prev.count(')')
            ):
                logical_lines[-1] = prev + ' ' + cleaned
            elif likely_wrapped_phrase:
                logical_lines[-1] = prev + ' ' + cleaned
            else:
                logical_lines.append(cleaned)
        else:
            logical_lines.append(cleaned)
        prev_was_header = False
    return logical_lines


def _is_education_term(segment: str) -> bool:
    """Return True if a token/phrase is an academic/education entry rather than a skill."""
    return bool(
        _DEGREE_HINT_RE.search(segment)
        or _EDUCATION_NOISE_RE.search(segment)
        or _INSTITUTION_RE.search(segment)
        or _ACADEMIC_SCORE_OR_GRADE_RE.search(segment)
        or _YEAR_RANGE_RE.search(segment)
        or re.match(r'^(?:19\d{2}|20[0-3]\d)$', segment.strip())
    )


def _strip_skill_category_prefix(text: str) -> str:
    """Strip explicit or recognized colon-less skill category prefixes."""
    stripped = _SKILL_CATEGORY_PREFIX_RE.sub('', text).strip()
    return _COLONLESS_SKILL_CATEGORY_PREFIX_RE.sub('', stripped).strip()


def _split_skill_tokens(line_body: str) -> list[str]:
    """Split a skill line on delimiters outside parentheses and unwrap recognized category groups."""
    raw_tokens: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    n = len(line_body)
    while i < n:
        ch = line_body[i]
        if ch == '(':
            depth += 1
            buf.append(ch)
            i += 1
        elif ch == ')':
            if depth > 0:
                depth -= 1
            buf.append(ch)
            i += 1
        elif depth == 0 and ch in ',;|•◦▪':
            token = ''.join(buf).strip()
            if token:
                raw_tokens.append(token)
            buf = []
            i += 1
        elif depth == 0 and ch == '/' and i > 0 and i + 1 < n and line_body[i - 1].isspace() and line_body[i + 1].isspace():
            token = ''.join(buf).strip()
            if token:
                raw_tokens.append(token)
            buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1
    tail = ''.join(buf).strip()
    if tail:
        raw_tokens.append(tail)

    tokens: list[str] = []
    for raw in raw_tokens:
        sub_tokens = (
            _EMBEDDED_SKILL_CATEGORY_RE.split(raw)
            if raw.count('(') == raw.count(')') and _EMBEDDED_SKILL_CATEGORY_RE.search(raw)
            else [raw]
        )
        for sub_raw in sub_tokens:
            cleaned = _strip_skill_category_prefix(sub_raw)
            if not cleaned:
                continue
            group_m = _PAREN_TECH_GROUP_RE.match(cleaned)
            if group_m:
                for item in re.split(r'[,|;•◦▪]+|\s+/\s+', group_m.group(1)):
                    part = item.strip()
                    if part and part.count('(') == part.count(')'):
                        tokens.append(part)
                continue
            if cleaned.count('(') != cleaned.count(')'):
                continue
            tokens.append(cleaned)
    return tokens


def extract_direct_skills(sections: dict[str, list[str]]) -> list[str]:
    """Extract skills listed in Skills sections, supplemented by concrete skills demonstrated in experience."""
    skill_lines = sections.get('skills', [])
    extracted: list[str] = []

    if skill_lines:
        for line in _join_skill_lines(skill_lines):
            line_clean = line.strip()
            if _NON_TECH_CATEGORY_RE.match(line_clean) or _SPOKEN_LANGUAGE_CATEGORY_RE.match(line_clean):
                continue
            line_body = _strip_skill_category_prefix(line)

            # If line is a prose responsibility or narrative sentence rather than a delimited skill list:
            # extract only explicit technical skills from it instead of blindly splitting on commas.
            is_prose = (
                bool(_RESPONSIBILITY_ACTION_START_RE.match(line_clean))
                or bool(_PROSE_SENTENCE_START_RE.match(line_clean))
                or (len(line_body.split()) > 7 and re.search(r'\b(?:responsible\s+for|in\s+charge\s+of|worked\s+on|duties\s+included)\b', line_body, re.IGNORECASE))
            )
            if is_prose:
                prose_techs = _extract_skills_from_lines([line_body])
                for pt in prose_techs:
                    if _is_valid_technical_skill(pt, sections=sections):
                        extracted.append(pt)
                continue

            for segment in _split_skill_tokens(line_body):
                if not segment:
                    continue
                if not _is_valid_technical_skill(segment, sections=sections):
                    continue
                skill = _normalize_skill(segment)
                if skill and _is_valid_technical_skill(skill, sections=sections):
                    extracted.append(skill)

    # Supplement with concrete technologies and competencies demonstrated in summary/highlights
    summary_lines = sections.get('summary', [])
    if summary_lines:
        for line in _join_skill_lines(summary_lines):
            line_clean = line.strip()
            if _NON_TECH_CATEGORY_RE.match(line_clean) or _SPOKEN_LANGUAGE_CATEGORY_RE.match(line_clean):
                continue
            line_body = _strip_skill_category_prefix(line)
            is_prose = (
                bool(_RESPONSIBILITY_ACTION_START_RE.match(line_clean))
                or bool(_PROSE_SENTENCE_START_RE.match(line_clean))
                or len(line_body.split()) > 7
            )
            if is_prose:
                prose_techs = _extract_skills_from_lines([line_body])
                for pt in prose_techs:
                    if _is_valid_technical_skill(pt, sections=sections):
                        extracted.append(pt)
            else:
                for segment in _split_skill_tokens(line_body):
                    if segment and _is_valid_technical_skill(segment, sections=sections):
                        skill = _normalize_skill(segment)
                        if skill and _is_valid_technical_skill(skill, sections=sections):
                            extracted.append(skill)

    # Supplement with concrete technologies and competencies demonstrated in experience descriptions
    # (Exclude employment header lines like employer names and dates by segmenting candidate blocks)
    exp_lines = sections.get('experience', []) + sections.get('internships', [])
    if exp_lines:
        blocks = _split_employment_blocks(exp_lines)
        # Use responsibility/bullet lines rather than employer/job title header lines
        resp_lines = [r for b in blocks for r in b.responsibilities] if blocks else exp_lines
        exp_skills = _extract_skills_from_lines(resp_lines)
        for s in exp_skills:
            if _is_valid_technical_skill(s, sections=sections):
                extracted.append(s)

    return _dedupe_skills(extracted)


def _extract_skills_from_lines(lines: list[str]) -> list[str]:
    """Extract skills explicitly mentioned in a block of lines using open-vocabulary structural segmentation and matching."""
    if not lines:
        return []

    unwrapped = _unwrap_hyphenated_lines(lines)
    found: list[tuple[int, str]] = []
    # Join with spaces so wrapped multi-word skills like "Transformer\nmodels" still match.
    project_text = ' '.join(unwrapped)

    # 1. Structural delimited lines: "Tech Stack:" / "Technologies:" / "Tools:"
    for line in unwrapped:
        stripped = _strip_bullet_prefix(line)
        m = _PROJECT_TECH_LINE_RE.match(stripped)
        if m:
            for token in re.split(r'[,|;•◦▪]+|\s+/\s+', m.group(1)):
                skill = _normalize_skill(token)
                if skill and len(skill) <= 80 and _is_valid_technical_skill(skill, resume_text=project_text):
                    pos = project_text.find(token.strip())
                    found.append((pos if pos >= 0 else len(project_text), skill))

    # 2. Match known canonical skills (handles common languages and frameworks)
    matched_spans: list[tuple[int, int]] = []
    for canonical in sorted(_KNOWN_TECH_SKILLS, key=len, reverse=True):
        if len(canonical) == 1 or canonical in {'JS', 'TS', 'Go'}:
            pattern = re.compile(r'(?<![A-Za-z0-9_.+#-])' + re.escape(canonical) + r'(?![A-Za-z0-9_+#])')
        elif canonical.startswith('.'):
            pattern = re.compile(r'(?<![A-Za-z0-9_])' + re.escape(canonical) + r'(?![A-Za-z0-9_])', re.IGNORECASE)
        else:
            pattern = re.compile(r'(?<![A-Za-z0-9_])' + re.escape(canonical) + r'(?![A-Za-z0-9_+#])', re.IGNORECASE)
        for m in pattern.finditer(project_text):
            span = (m.start(), m.end())
            if any(s <= span[0] and span[1] <= e for s, e in matched_spans):
                continue
            matched_spans.append(span)
            found.append((m.start(), _normalize_skill(canonical)))

    found.sort(key=lambda pair: pair[0])
    return _dedupe_skills([skill for _, skill in found])


def extract_project_skills(sections: dict[str, list[str]]) -> list[str]:
    """Extract only technical skills explicitly mentioned in the Projects section."""
    project_lines = sections.get('projects', [])
    if not project_lines:
        return []
    non_model_meta_lines = [
        ln for ln in _merge_project_wrapped_lines(project_lines)
        if not _PROJECT_MODEL_OR_ALGO_LINE_RE.match(_strip_bullet_prefix(ln))
    ]
    return [
        s for s in _extract_skills_from_lines(non_model_meta_lines)
        if s not in _CLASSICAL_ML_ALGORITHMS
    ]


_LINK_ONLY_LABEL_RE = re.compile(r'^(?:github(?:\s+link)?|live\s+demo|demo)$', re.IGNORECASE)


def _extract_standalone_domain_label(line: str) -> str | None:
    """Return a recognized domain subtitle when a line is purely domain label(s), excluding link/demo labels."""
    cleaned = _PROJECT_URL_RE.sub('', line).strip(' |–—-•◦▪')
    if not cleaned:
        return None
    if _DOMAIN_LABEL_RE.match(cleaned) and not _LINK_ONLY_LABEL_RE.match(cleaned):
        return cleaned
    parts = [p.strip() for p in re.split(r'\s*[|/]\s*', cleaned) if p.strip()]
    if len(parts) >= 2 and all(_DOMAIN_LABEL_RE.match(p) and not _LINK_ONLY_LABEL_RE.match(p) for p in parts):
        return cleaned
    return None


def _is_domain_or_link_line(line: str) -> bool:
    """Return True if a line is only a domain label, GitHub/demo label, or URL."""
    cleaned = _PROJECT_URL_RE.sub('', line).strip(' |–—-•◦▪')
    if not cleaned:
        return True
    if _DOMAIN_LABEL_RE.match(cleaned):
        return True
    parts = [p.strip() for p in re.split(r'\s*[|–—/]\s*', cleaned) if p.strip()]
    return len(parts) >= 2 and all(_DOMAIN_LABEL_RE.match(p) for p in parts)


def _strip_inline_domain_labels(text: str) -> str:
    """Strip inline compound domain badges and un-delimited trailing domain labels."""
    cleaned = _COMPOUND_DOMAIN_LABEL_RE.sub(' ', text)
    cleaned = _HORIZONTAL_WS_RE.sub(' ', cleaned).strip()
    m = _TRAILING_DOMAIN_LABEL_RE.search(cleaned)
    if m:
        prefix = cleaned[:m.start()].strip()
        label = m.group('label')
        is_compound = '/' in label or '&' in label
        if prefix and (is_compound or not _PREPOSITION_TAIL_RE.search(prefix)):
            cleaned = prefix
    return cleaned


def _clean_project_heading_name(raw_name: str) -> str:
    """Strip trailing/leading domain labels and URLs from a project heading."""
    without_urls = _PROJECT_URL_RE.sub('', raw_name).strip(' |–—-')
    # Strip trailing parenthesized domain label like "(Full Stack Web Development)".
    paren_m = re.search(r'\s*\(([^()]+)\)\s*$', without_urls)
    if paren_m and _DOMAIN_LABEL_RE.match(paren_m.group(1).strip()):
        without_urls = without_urls[:paren_m.start()].strip(' |–—-')
    parts = [p.strip() for p in re.split(r'\s*\|\s*', without_urls) if p.strip()]
    kept: list[str] = []
    for p in parts:
        if _DOMAIN_LABEL_RE.match(p):
            continue
        # Strip leading/trailing dash-separated domain labels while preserving internal dashes (e.g. "TALQS – ...").
        dash_parts = re.split(r'\s+[–—-]\s+', p)
        while dash_parts and _DOMAIN_LABEL_RE.match(dash_parts[-1].strip()):
            dash_parts.pop()
        while dash_parts and _DOMAIN_LABEL_RE.match(dash_parts[0].strip()):
            dash_parts.pop(0)
        if dash_parts:
            kept.append(' – '.join(dash_parts) if len(dash_parts) > 1 and '–' in p else ' - '.join(dash_parts))
    result = ' | '.join(kept) if kept else ''
    return _strip_inline_domain_labels(result)


def _extract_heading_inline_domain(raw_name: str) -> str | None:
    """Extract a recognized domain label embedded on a project heading line."""
    without_urls = _PROJECT_URL_RE.sub('', raw_name).strip(' |–—-')
    paren_m = re.search(r'\s*\(([^()]+)\)\s*$', without_urls)
    if paren_m:
        dom = _extract_standalone_domain_label(paren_m.group(1).strip())
        if dom:
            return dom
        without_urls = without_urls[:paren_m.start()].strip(' |–—-')
    for p in (seg.strip() for seg in re.split(r'\s*\|\s*', without_urls) if seg.strip()):
        dom = _extract_standalone_domain_label(p)
        if dom:
            return dom
        dash_parts = re.split(r'\s+[–—-]\s+', p)
        if len(dash_parts) >= 2:
            for candidate in (dash_parts[-1].strip(), dash_parts[0].strip()):
                dom = _extract_standalone_domain_label(candidate)
                if dom:
                    return dom
    m = _TRAILING_DOMAIN_LABEL_RE.search(without_urls)
    if m:
        prefix = without_urls[:m.start()].strip()
        label = m.group('label').strip()
        is_compound = '/' in label or '&' in label
        if prefix and (is_compound or not _PREPOSITION_TAIL_RE.search(prefix)):
            return _extract_standalone_domain_label(label)
    return None


_GENERIC_PROJECT_SUBTITLE_RE = re.compile(
    r'^(?:(?:final\s+year|capstone|academic|mini|minor|major|senior|graduation)\s+project)$',
    re.IGNORECASE,
)


def _is_project_date_only_line(text: str) -> bool:
    """Return True when a line is purely a date, month-year, or date range."""
    cleaned = text.strip(' |–—-•◦▪')
    if not cleaned:
        return False
    return bool(
        _PURE_DATE_TOKEN_RE.match(cleaned)
        or _EMPLOYMENT_DURATION_RE.fullmatch(cleaned)
        or _YEAR_RANGE_RE.fullmatch(cleaned)
    )


def _is_delimited_project_skill_line(line: str) -> bool:
    """Return True when a comma/pipe/semicolon-delimited line is a skill list (optionally with a leading/trailing date)."""
    if not any(sep in line for sep in (',', '|', ';')):
        return False
    parts = [p.strip() for p in re.split(r'[,|;]+', line) if p.strip()]
    if len(parts) < 2:
        return False
    non_date_parts = [p for p in parts if not _is_project_date_only_line(p)]
    if len(non_date_parts) < 2 or len(parts) - len(non_date_parts) > 1:
        return False
    return _is_skill_list(non_date_parts)


_SKILL_PROFICIENCY_PREFIX_RE = re.compile(
    r'^(?:learning|basic|intermediate|advanced|familiar\s+with|working\s+with)\s+',
    re.IGNORECASE,
)


def _is_mixed_subtitle_tech_line(line: str) -> bool:
    """Return True when a non-sentence line is a descriptive subtitle followed by >=2 recognized technologies."""
    cleaned = _strip_bullet_prefix(line).strip()
    if (
        not cleaned
        or cleaned.endswith(('.', '!', '?'))
        or _PROJECT_ACTION_START_RE.match(cleaned)
        or _PROSE_SENTENCE_START_RE.match(cleaned)
        or ',' not in cleaned
    ):
        return False
    parts = [p.strip() for p in re.split(r'[,|;]+', cleaned) if p.strip()]
    if len(parts) < 3 or len(parts[0].split()) > 8:
        return False
    tail = parts[1:]
    if not all(1 <= len(p.split()) <= 4 for p in tail):
        return False

    def _matches_known_tech(token: str) -> bool:
        base = re.sub(r'\s*\([^)]*\)$', '', token).strip()
        stripped = _SKILL_PROFICIENCY_PREFIX_RE.sub('', base).strip()
        return base.lower() in _TECH_SKILLS_LOWER or stripped.lower() in _TECH_SKILLS_LOWER

    tech_hits = sum(1 for p in tail if _matches_known_tech(p))
    return tech_hits >= 2


def _is_project_heading_line(line: str, current_has_body: bool, current_has_name: bool) -> bool:
    """Determine whether a project section line starts a new project entry."""
    if _BULLET_PREFIX_RE.match(line):
        return False
    if (
        _PROJECT_META_LINE_RE.match(line)
        or _PROJECT_META_HEADING_ONLY_RE.match(line)
        or _is_domain_or_link_line(line)
        or _GENERIC_PROJECT_SUBTITLE_RE.match(line.strip())
        or _is_project_date_only_line(line)
    ):
        return False
    if _is_delimited_project_skill_line(line) or _is_mixed_subtitle_tech_line(line):
        return False
    if _PROJECT_NUMBERED_HEADING_RE.match(line):
        return True
    # Lowercase start is a wrapped continuation of a heading or bullet, never a new heading.
    if re.match(r'^[a-z]', line):
        return False
    # "Project Title: description..." (not a metadata key)
    colon_match = re.match(r'^([A-Za-z0-9][A-Za-z0-9 &/+()._-]{1,90}):\s*(.*)$', line)
    if colon_match and not _PROJECT_ACTION_START_RE.match(colon_match.group(1)):
        return True
    # Standalone title line (either the very first project title, after a previous project's body,
    # or an adjacent title in a two-column layout when no prose/bullet body has started yet).
    words = line.split()
    is_stacked_title = (
        len(words) <= 6
        and len(line) <= 60
        and sum(1 for w in words if w and w[0].isupper()) >= min(2, len(words))
    )
    if (
        len(line) <= 140
        and not line.endswith('.')
        and not _PROJECT_ACTION_START_RE.match(line)
        and not _PROSE_SENTENCE_START_RE.match(line)
        and (
            current_has_body
            or not current_has_name
            or is_stacked_title
        )
    ):
        return True
    return False


_PROJECT_TECH_HEADING_ONLY_RE = re.compile(
    r'^(?:tech(?:nologies(?:\s+used)?|\s*stack)?|tools?(?:\s*used)?|built\s+with|stack)\s*:?\s*$',
    re.IGNORECASE,
)


def _is_tech_list_continuation(line: str) -> bool:
    """Return True when a line looks like a delimited technology list continuing a tech heading."""
    cleaned = line.strip()
    if (
        not cleaned
        or _PROJECT_ACTION_START_RE.match(cleaned)
        or _PROSE_SENTENCE_START_RE.match(cleaned)
        or _PROJECT_META_HEADING_ONLY_RE.match(cleaned)
        or (cleaned.endswith('.') and len(cleaned.split()) >= 5)
    ):
        return False
    parts = [p.strip() for p in re.split(r'[,|;]+|\s+/\s+', cleaned) if p.strip()]
    if not parts or not all(len(p.split()) <= 4 for p in parts):
        return False
    if len(parts) == 1 and len(cleaned.split()) > 3:
        return False
    return any(p.lower() in _TECH_SKILLS_LOWER for p in parts) or _is_skill_list(parts)


def _merge_project_wrapped_lines(project_lines: list[str]) -> list[str]:
    """Unwrap hyphenation and join PDF-wrapped heading/bullet continuation lines."""
    unwrapped = _unwrap_hyphenated_lines(project_lines)
    merged: list[str] = []
    for line in unwrapped:
        is_bullet = bool(_BULLET_PREFIX_RE.match(line))
        is_meta = bool(_PROJECT_META_LINE_RE.match(_strip_bullet_prefix(line)))
        is_numbered = bool(_PROJECT_NUMBERED_HEADING_RE.match(line))
        is_domain_or_link = _is_domain_or_link_line(line)

        if merged and not is_bullet and not is_meta and not is_numbered and not is_domain_or_link:
            prev = merged[-1]
            prev_clean = _strip_bullet_prefix(prev)
            if _PROJECT_TECH_HEADING_ONLY_RE.match(prev_clean) and _is_tech_list_continuation(line):
                merged[-1] = f"{prev_clean.rstrip(':').strip()}: {line.strip()}"
                continue
            if (
                (_PROJECT_TECH_LINE_RE.match(prev_clean) or _PROJECT_MODEL_OR_ALGO_LINE_RE.match(prev_clean))
                and prev_clean.rstrip().endswith((',', '|', ';'))
                and _is_tech_list_continuation(line)
            ):
                merged[-1] = f"{prev.rstrip()} {line.strip()}"
                continue
            starts_lowercase = bool(re.match(r'^[a-z]', line))
            if _is_domain_or_link_line(prev):
                # If domain/link lines sit between a wrapped heading and its lowercase continuation, attach to that heading.
                if starts_lowercase:
                    target_idx = len(merged) - 1
                    while target_idx >= 0 and _is_domain_or_link_line(merged[target_idx]):
                        target_idx -= 1
                    if target_idx >= 0:
                        target = merged[target_idx]
                        target_is_bullet = bool(_BULLET_PREFIX_RE.match(target))
                        target_is_meta = bool(_PROJECT_META_LINE_RE.match(_strip_bullet_prefix(target)))
                        if not target_is_bullet and not target_is_meta and not target.endswith('.'):
                            merged[target_idx] = _strip_inline_domain_labels(target) + ' ' + line
                            continue
                merged.append(line)
                continue
            prev_is_bullet = bool(_BULLET_PREFIX_RE.match(prev))
            prev_is_meta = bool(_PROJECT_META_LINE_RE.match(_strip_bullet_prefix(prev)))
            prev_is_heading_like = not prev_is_bullet and not prev_is_meta and not prev.endswith('.')
            prev_incomplete = bool(_CONTINUATION_TAIL_RE.search(prev)) or prev.count('(') > prev.count(')')
            if (
                starts_lowercase
                or (prev_is_bullet and (prev_incomplete or (not prev.endswith('.') and len(line) <= 100 and not _is_project_heading_line(line, True, True))))
                or (prev_is_heading_like and prev_incomplete)
            ):
                base = _strip_inline_domain_labels(prev) if prev_is_heading_like else prev
                merged[-1] = base + ' ' + line
                continue
        merged.append(line)
    return merged


def _split_project_blocks(project_lines: list[str]) -> list[tuple[str, list[str]]]:
    """Split wrapped project lines into (project_name, block_lines) tuples."""
    merged = _merge_project_wrapped_lines(project_lines)
    blocks: list[tuple[str, list[str]]] = []
    current_name = ''
    current_lines: list[str] = []
    current_has_body = False

    for line in merged:
        is_bullet = bool(_BULLET_PREFIX_RE.match(line))
        is_meta = bool(_PROJECT_META_LINE_RE.match(_strip_bullet_prefix(line)))

        if _is_project_heading_line(line, current_has_body, bool(current_name)):
            if current_name or current_lines:
                blocks.append((current_name, current_lines))
            current_lines = []
            current_has_body = False

            num_match = _PROJECT_NUMBERED_HEADING_RE.match(line)
            heading_text = num_match.group(1).strip() if num_match else line

            colon_match = re.match(r'^([A-Za-z0-9][A-Za-z0-9 &/+()._-]{1,90}):\s*(.*)$', heading_text)
            if colon_match and not _PROJECT_ACTION_START_RE.match(colon_match.group(1)):
                current_name = _clean_project_heading_name(colon_match.group(1).strip())
                inline_desc = _PROJECT_URL_RE.sub('', colon_match.group(2)).strip()
                inline_domain = _extract_standalone_domain_label(inline_desc) if inline_desc else None
                if inline_domain:
                    current_lines.append(inline_domain)
                elif inline_desc and not _is_domain_or_link_line(inline_desc):
                    is_inline_body = (
                        inline_desc.endswith(('.', '!', '?'))
                        or bool(_PROJECT_ACTION_START_RE.match(inline_desc))
                        or bool(_PROSE_SENTENCE_START_RE.match(inline_desc))
                        or len(inline_desc.split()) >= 7
                    )
                    if is_inline_body or _is_mixed_subtitle_tech_line(inline_desc) or _is_delimited_project_skill_line(inline_desc):
                        current_lines.append(inline_desc)
                        if is_inline_body:
                            current_has_body = True
            elif '|' in heading_text:
                raw_segments = [_PROJECT_URL_RE.sub('', seg).strip() for seg in heading_text.split('|')]
                pipe_parts: list[str] = []
                pipe_domains: list[str] = []
                for p in raw_segments:
                    if not p:
                        continue
                    dom = _extract_standalone_domain_label(p)
                    if dom:
                        pipe_domains.append(dom)
                    elif not _is_domain_or_link_line(p):
                        pipe_parts.append(p)
                current_name = _clean_project_heading_name(pipe_parts[0]) if pipe_parts else ''
                for extra in pipe_parts[1:]:
                    current_lines.append(extra)
                    current_has_body = True
                for dom in pipe_domains:
                    current_lines.append(dom)
            else:
                current_name = _clean_project_heading_name(heading_text)
                inline_domain = _extract_heading_inline_domain(heading_text)
                if inline_domain:
                    current_lines.append(inline_domain)
            continue

        current_lines.append(line)
        if is_bullet or is_meta or line.endswith('.') or _PROSE_SENTENCE_START_RE.match(line):
            current_has_body = True

    if current_name or current_lines:
        blocks.append((current_name, current_lines))

    # In two-column PDFs, consecutive project titles precede their respective descriptions.
    # Pair consecutive empty-body headings with matching prose lines in tail_lines.
    i = 0
    while i < len(blocks) - 1:
        if blocks[i][0] and not blocks[i][1]:
            run_end = i + 1
            while run_end < len(blocks) - 1 and blocks[run_end][0] and not blocks[run_end][1]:
                run_end += 1
            run_len = run_end - i + 1
            tail_lines = blocks[run_end][1]
            if blocks[run_end][0] and len(tail_lines) >= run_len and all(
                not _BULLET_PREFIX_RE.match(ln) and not _PROJECT_META_LINE_RE.match(ln)
                for ln in tail_lines
            ):
                heading_names = [blocks[i + offset][0] for offset in range(run_len)]
                heading_word_sets = [
                    {w.lower() for w in re.findall(r'\b[a-zA-Z]{3,}\b', h)}
                    for h in heading_names
                ]
                assigned: list[list[str]] = [[] for _ in range(run_len)]
                current_h = 0
                for line_idx, ln in enumerate(tail_lines):
                    ln_words = {w.lower() for w in re.findall(r'\b[a-zA-Z]{3,}\b', ln)}
                    best_h = current_h
                    for h_idx in range(current_h + 1, run_len):
                        if heading_word_sets[h_idx] & ln_words:
                            best_h = h_idx
                            break
                    current_h = best_h
                    assigned[current_h].append(ln)

                if all(assigned):
                    for offset in range(run_len):
                        blocks[i + offset] = (blocks[i + offset][0], assigned[offset])
                    i = run_end + 1
                    continue
                elif len(tail_lines) == run_len:
                    for offset in range(run_len):
                        blocks[i + offset] = (blocks[i + offset][0], [tail_lines[offset]])
                    i = run_end + 1
                    continue
        i += 1

    # Collapse an unpaired empty-body heading into its immediate subtitle/body block
    # when two-column pairing did not apply.
    collapsed: list[tuple[str, list[str]]] = []
    idx = 0
    while idx < len(blocks):
        name, lines = blocks[idx]
        has_substantive_body = any(
            ln.strip()
            and not _is_domain_or_link_line(_strip_bullet_prefix(ln))
            and not _is_project_date_only_line(_strip_bullet_prefix(ln))
            for ln in lines
        )
        if (
            name
            and not has_substantive_body
            and idx + 1 < len(blocks)
            and blocks[idx + 1][0]
            and blocks[idx + 1][1]
            and not _PROJECT_NUMBERED_HEADING_RE.match(blocks[idx + 1][0])
        ):
            next_name, next_lines = blocks[idx + 1]
            merged_lines = list(lines)
            if not _GENERIC_PROJECT_SUBTITLE_RE.match(next_name.strip()):
                merged_lines.append(next_name)
            merged_lines.extend(next_lines)
            collapsed.append((name, merged_lines))
            idx += 2
            continue
        collapsed.append((name, lines))
        idx += 1
    blocks = collapsed

    valid_blocks: list[tuple[str, list[str]]] = []
    for name, lines in blocks:
        if name.strip():
            valid_blocks.append((name, lines))
        else:
            substantive = [
                ln for ln in lines
                if ln.strip() and not _is_domain_or_link_line(ln) and not _PROJECT_URL_RE.fullmatch(ln.strip())
            ]
            if substantive:
                valid_blocks.append((name, lines))
    return valid_blocks


_RESULT_CLAUSE_SPLIT_RE = re.compile(
    r'(?:,\s+(?=(?:achieving|improving|reducing|increasing|boosting|outperforming|resulting\s+in|leading\s+to|yielding|delivering)\b)'
    r'|\s+and\s+(?=(?:achieved|achieving|improved|improving|reduced|reducing|increased|increasing|boosted|boosting|outperformed|outperforming|resulted\s+in|resulting\s+in|led\s+to|leading\s+to|yielded|yielding|delivered|delivering)\b)'
    r'|\s+(?=with\s+(?:~|approx\.?|approximately|about|around|nearly|over|up\s+to)?\s*\d+(?:\.\d+)?%))',
    re.IGNORECASE,
)


def _has_quantitative_metric_evidence(text: str) -> bool:
    """Return True only when text contains an explicit numeric/quantitative measurement."""
    return bool(_QUANTITATIVE_METRIC_EVIDENCE_RE.search(text) or _QUANTITATIVE_DETAIL_RE.search(text))


def _split_contribution_and_result(text: str) -> tuple[list[str], list[str]]:
    """Separate implementation details from explicit quantitative performance claims within a line."""
    contributions: list[str] = []
    results: list[str] = []
    for seg in re.split(r'(?<=[.!?])\s+|;\s+', text):
        seg = seg.strip()
        if not seg:
            continue
        if _RESULT_HINT_RE.search(seg):
            cur = seg
            split_any = False
            while True:
                parts = _RESULT_CLAUSE_SPLIT_RE.split(cur, maxsplit=1)
                if (
                    len(parts) == 2
                    and len(parts[0].split()) >= 3
                    and not _QUANTITATIVE_METRIC_EVIDENCE_RE.search(parts[0])
                ):
                    res_clause = re.sub(r'^and\s+', '', parts[1].strip(), flags=re.IGNORECASE)
                    if res_clause and _has_quantitative_metric_evidence(res_clause):
                        contributions.append(parts[0].strip(' ,;'))
                        cur = res_clause[0].upper() + res_clause[1:]
                        split_any = True
                        continue
                break
            if split_any:
                results.append(cur)
                continue
            if _has_quantitative_metric_evidence(seg):
                paren_metrics: list[str] = []
                def _extract_paren_metric(match: re.Match[str]) -> str:
                    inner = match.group(1).strip()
                    if _has_quantitative_metric_evidence(inner) and _RESULT_HINT_RE.search(inner):
                        paren_metrics.append(inner)
                        return ""
                    return match.group(0)
                stripped_seg = re.sub(r'\s*\(([^()]+)\)', _extract_paren_metric, seg)
                if paren_metrics:
                    results.extend(paren_metrics)
                    cleaned_seg = re.sub(r'\s+([.,;!?])', r'\1', " ".join(stripped_seg.split())).strip()
                    if cleaned_seg:
                        contributions.append(cleaned_seg)
                else:
                    results.append(seg)
            else:
                contributions.append(seg)
        else:
            contributions.append(seg)
    return contributions, results


def _condense_bullet_clause(bullet: str) -> str:
    """Shorten a bullet to its core action/object clause for a summary while preserving technical and numeric details."""
    core = bullet.rstrip('. ').strip()
    # Trim trailing tool/scale modifiers only when the preceding prefix is already a self-contained clause (>= 5 words).
    m = re.search(r'\s+(?:with|using|across|over|via|for)\b', core, re.IGNORECASE)
    if m and len(core[:m.start()].split()) >= 5:
        core = core[:m.start()].strip()
    return core


def _build_concise_project_description(
    project_name: str,
    features: list[str],
    results: list[str],
) -> str:
    """Build a one-line purpose summary from existing bullets. No title prefix, no invented info."""
    bullets = features or results
    if not bullets:
        return ''
    # Use only the first bullet's condensed clause as the summary.
    clause = _condense_bullet_clause(bullets[0])
    if not clause:
        clause = _condense_bullet_clause(bullets[-1]) if len(bullets) > 1 else ''
    if not clause:
        return ''
    # Capitalize and terminate.
    return clause[0].upper() + clause[1:] + '.' if clause else ''


_PROJECT_STACK_VERB_RE = re.compile(
    r'\b(?:Built|Developed|Generated|Implemented|Created|Designed|Automated|Engineered|Enabled|Integrated|Deployed)\b'
)


def _strip_leading_skill_stack(line: str) -> str:
    """Strip a leading comma-separated technology stack concatenated before a project contribution verb."""
    if ',' not in line:
        return line
    for m in _PROJECT_STACK_VERB_RE.finditer(line):
        if m.start() == 0:
            continue
        prefix = line[:m.start()].strip()
        if ',' not in prefix:
            continue
        parts = [p.strip() for p in prefix.split(',') if p.strip()]
        if (
            len(parts) >= 2
            and all(len(p.split()) <= 4 for p in parts)
            and _is_skill_list(parts)
            and len(line[m.start():].split()) >= 3
        ):
            return line[m.start():].strip()
    return line


_CV_TECH_LOWER = {
    'opencv', 'cnn', 'resnet', 'yolo', 'gan', 'srcnn', 'computer vision',
}
_CV_TASK_RE = re.compile(
    r'\b(?:image|images|imaging|fingerprint|ridge|ocr|object\s+detection|segmentation|'
    r'facial|face\s+recognition|video|frame|super[- ]resolution|visual|computer\s+vision)\b',
    re.IGNORECASE,
)
_DEVOPS_TECH_LOWER = {
    'jenkins', 'docker', 'kubernetes', 'terraform', 'github actions',
    'gitlab ci', 'sonarqube', 'circleci', 'argocd', 'devops',
}
_DEVOPS_TASK_RE = re.compile(
    r'\b(?:ci/cd|continuous\s+integration|continuous\s+deployment|pipeline|containeriz(?:e|ed|ing)|'
    r'orchestrat(?:e|ed|ing)|deployment|automated\s+build|infrastructure\s+as\s+code|iac|'
    r'static\s+analysis|code\s+quality)\b',
    re.IGNORECASE,
)
_GENAI_STRONG_TECH_LOWER = {
    'llm', 'rag', 'gpt', 'llama', 'generative ai',
}
_GENAI_SUPPORTING_TECH_LOWER = {
    'langchain', 'hugging face', 'chromadb', 'faiss', 'pinecone',
}
_GENAI_GENERATION_TASK_RE = re.compile(
    r'\b(?:rag|retrieval[- ]augmented|llm|large\s+language\s+models?|'
    r'generative\s+ai|text\s+generation|prompt\s+engineering|chatbot|conversational\s+ai)\b',
    re.IGNORECASE,
)
_GENAI_SHARED_TASK_RE = re.compile(
    r'\b(?:embeddings?|vector\s+(?:search|store|database|retrieval)|'
    r'semantic\s+search|question[- ]answering|document\s+qa|qa\s+system|information\s+retrieval)\b',
    re.IGNORECASE,
)
_NLP_TECH_LOWER = {
    'nlp', 'natural language processing (nlp)', 'nltk', 'spacy',
    'bert', 't5', 'roberta', 'transformers', 'transformer models',
}
_NLP_DISTINCT_TASK_RE = re.compile(
    r'\b(?:nlp|natural\s+language|text\s+classification|sentiment|summarization|'
    r'named\s+entity|ner|tokenization|language\s+modeling|translation)\b',
    re.IGNORECASE,
)
_NLP_SHARED_TASK_RE = re.compile(
    r'\b(?:question[- ]answering|document\s+qa|information\s+retrieval)\b',
    re.IGNORECASE,
)
_FRONTEND_TECH_LOWER = {
    'react', 'next.js', 'angular', 'vue', 'vue.js', 'svelte',
    'html', 'html5', 'css', 'css3', 'tailwind css', 'bootstrap',
}
_BACKEND_OR_DB_TECH_LOWER = {
    'fastapi', 'django', 'flask', 'express.js', 'node.js', 'spring boot',
    'ruby on rails', 'asp.net', 'postgresql', 'mysql', 'mongodb', 'sqlite',
    'redis', 'firebase', 'supabase', 'dynamodb',
}
_WEB_TASK_RE = re.compile(
    r'\b(?:full[- ]stack|web\s+app(?:lication)?|responsive|rest\s+api|endpoints?|'
    r'authentication|dashboard|frontend|backend|portal|e[- ]commerce|crud)\b',
    re.IGNORECASE,
)
_BI_DEDICATED_TECH_LOWER = {
    'power bi', 'powerbi', 'tableau', 'looker', 'excel',
}
_BI_VIZ_TECH_LOWER = {
    'matplotlib', 'seaborn',
}
_BI_ANALYTICS_TECH_LOWER = {
    'sql', 'mysql', 'postgresql', 'sqlite', 'pandas', 'numpy', 'scipy',
}
_BI_TASK_RE = re.compile(
    r'\b(?:dashboard|dashboards|business\s+intelligence|kpi|kpis|'
    r'exploratory\s+data\s+analysis|eda|data\s+visualization|visualizations?|'
    r'business\s+reporting|dashboard\s+reporting|revenue\s+analysis|sales\s+analysis|'
    r'category\s+performance|churn\s+analysis|retention\s+analysis|cohort\s+analysis|'
    r'customer\s+behavior|customer\s+analytics|drop[- ]off|sla\s+monitoring|'
    r'statistical\s+summar(?:y|ies)|operational\s+analysis)\b',
    re.IGNORECASE,
)
_ML_PREDICTIVE_TECH_LOWER = {
    'scikit-learn', 'xgboost', 'lightgbm', 'tensorflow', 'pytorch', 'keras',
    'machine learning', 'deep learning',
} | {algo.lower() for algo in _CLASSICAL_ML_ALGORITHMS}
_ML_TECH_LOWER = _ML_PREDICTIVE_TECH_LOWER | {'pandas', 'numpy', 'scipy'}
_ML_TASK_RE = re.compile(
    r'\b(?:predict(?:ion|ive|ing)?|classif(?:y|ication|ier)|regression|clustering|'
    r'anomaly\s+detection|forecast(?:ing)?|recommendation|feature\s+engineering)\b',
    re.IGNORECASE,
)


def _infer_project_domain(
    technologies: list[str],
    models_or_algorithms: list[str],
    description: str,
    contributions: list[str],
) -> str | None:
    """Infer a project domain only when corroborating tech and task evidence exists without ambiguity."""
    tech_lower = {t.strip().lower() for t in technologies + models_or_algorithms if isinstance(t, str) and t.strip()}
    if not tech_lower:
        return None
    task_text = " ".join([description, *contributions]).strip()
    if not task_text:
        return None

    has_bi_task = bool(_BI_TASK_RE.search(task_text))
    has_dedicated_bi = bool(tech_lower & _BI_DEDICATED_TECH_LOWER) and has_bi_task
    has_bi_tech = bool(tech_lower & _BI_DEDICATED_TECH_LOWER) or len(tech_lower & _BI_ANALYTICS_TECH_LOWER) >= 2
    bi_match = has_bi_tech and has_bi_task

    matched: list[str] = []
    if (tech_lower & _CV_TECH_LOWER) and _CV_TASK_RE.search(task_text):
        matched.append("Computer Vision")
    if len(tech_lower & _DEVOPS_TECH_LOWER) >= 2 and _DEVOPS_TASK_RE.search(task_text):
        matched.append("DevOps / CI/CD")
    has_genai_gen_task = bool(_GENAI_GENERATION_TASK_RE.search(task_text))
    has_genai_any_task = has_genai_gen_task or bool(_GENAI_SHARED_TASK_RE.search(task_text))
    genai_match = (
        (bool(tech_lower & _GENAI_STRONG_TECH_LOWER) and has_genai_any_task)
        or (bool(tech_lower & _GENAI_SUPPORTING_TECH_LOWER) and has_genai_gen_task)
    )
    has_nlp_tech = bool(tech_lower & _NLP_TECH_LOWER)
    nlp_distinct_match = has_nlp_tech and bool(_NLP_DISTINCT_TASK_RE.search(task_text))
    nlp_shared_match = has_nlp_tech and bool(_NLP_SHARED_TASK_RE.search(task_text))

    if genai_match:
        matched.append("Generative AI")
    if nlp_distinct_match or (not genai_match and nlp_shared_match):
        matched.append("Natural Language Processing (NLP)")
    if (tech_lower & _FRONTEND_TECH_LOWER) and (tech_lower & _BACKEND_OR_DB_TECH_LOWER) and _WEB_TASK_RE.search(task_text):
        matched.append("Full-Stack Web Development")

    if len(matched) > 1:
        return None
    if len(matched) == 1:
        return matched[0]

    has_ml_task = bool(_ML_TASK_RE.search(task_text))
    ml_match = bool(tech_lower & _ML_TECH_LOWER) and has_ml_task
    has_substantial_ml = bool(tech_lower & _ML_PREDICTIVE_TECH_LOWER) and has_ml_task

    if bi_match and ml_match:
        if has_dedicated_bi and has_substantial_ml:
            return None
        if has_substantial_ml:
            return "Machine Learning"
        return "Data Analytics / Business Intelligence"
    if bi_match:
        return "Data Analytics / Business Intelligence"
    if ml_match:
        return "Machine Learning"
    return None


_BACKEND_TASK_RE = re.compile(
    r'\b(?:api|apis|rest|graphql|backend|server|microservice|microservices|endpoint|endpoints|database|auth|authentication|crud)\b',
    re.IGNORECASE,
)
_FRONTEND_TASK_RE = re.compile(
    r'\b(?:frontend|ui|ux|responsive|component|components|spa|interface|client|browser|page|pages)\b',
    re.IGNORECASE,
)
_CLOUD_TECH_LOWER = {
    'aws', 'azure', 'gcp', 'google cloud', 'aws ec2', 's3', 'lambda',
    'terraform', 'kubernetes', 'docker', 'cloud computing',
}
_CLOUD_TASK_RE = re.compile(
    r'\b(?:cloud|serverless|aws|azure|gcp|ec2|s3|deploy|deployment|infrastructure|iaas|paas)\b',
    re.IGNORECASE,
)
_DEEP_LEARNING_TECH_LOWER = {
    'pytorch', 'tensorflow', 'keras', 'cnn', 'resnet', 'yolo', 'gan', 'deep learning',
}
_MOBILE_TECH_LOWER = {'android', 'ios', 'flutter', 'react native', 'kotlin', 'swift'}
_MOBILE_TASK_RE = re.compile(r'\b(?:mobile|android|ios|app)\b', re.IGNORECASE)
_DISTRIBUTED_TECH_LOWER = {
    'grpc', 'kafka', 'rabbitmq', 'redis', 'zookeeper', 'etcd', 'consul',
    'kubernetes', 'spark', 'hadoop', 'distributed systems',
}
_DISTRIBUTED_TASK_RE = re.compile(
    r'\b(?:distributed|consensus|replication|sharding|partition(?:ing)?|'
    r'fault[- ]tolerant|raft|paxos|message\s+queue|pub/?sub|worker\s+nodes?)\b',
    re.IGNORECASE,
)
_EMBEDDED_TECH_LOWER = {
    'c', 'c++', 'embedded c', 'rtos', 'freertos', 'arduino', 'stm32', 'esp32',
    'raspberry pi', 'vhdl', 'verilog', 'arm', 'microcontroller', 'embedded systems',
}
_EMBEDDED_TASK_RE = re.compile(
    r'\b(?:embedded|firmware|microcontroller|rtos|fpga|hardware|sensor|iot|'
    r'uart|spi|i2c|gpio|real[- ]time)\b',
    re.IGNORECASE,
)
_MULTI_AGENT_TECH_LOWER = {
    'langchain', 'langgraph', 'autogen', 'crewai', 'multi-agent systems', 'llm', 'gpt',
}
_MULTI_AGENT_TASK_RE = re.compile(
    r'\b(?:multi[- ]agent|agentic|autonomous\s+agents?|agent\s+orchestration|collaborating\s+agents?)\b',
    re.IGNORECASE,
)
_SPEECH_TECH_LOWER = {
    'whisper', 'wav2vec', 'kaldi', 'librosa', 'pyaudio', 'speechbrain',
    'asr', 'tts', 'speech processing',
}
_SPEECH_TASK_RE = re.compile(
    r'\b(?:speech|asr|speech[- ]to[- ]text|text[- ]to[- ]speech|tts|voice|'
    r'audio\s+transcription|speaker\s+diarization|phoneme)\b',
    re.IGNORECASE,
)


def infer_project_domain(
    technologies: list[str],
    contributions: list[str],
    metrics: list[str] | None = None,
    models_or_algorithms: list[str] | None = None,
) -> str | None:
    """Public wrapper around `_infer_project_domain` using technologies, contributions, and metrics."""
    combined_contributions = [*(contributions or []), *(metrics or [])]
    return _infer_project_domain(
        list(technologies or []),
        list(models_or_algorithms or []),
        "",
        combined_contributions,
    )


def is_technical_domain_supported(
    domain: str,
    technologies: list[str],
    contributions: list[str],
    metrics: list[str] | None = None,
) -> bool:
    """Return True when a canonical technical domain has corroborating tech and task evidence."""
    tech_lower = {t.strip().lower() for t in (technologies or []) if isinstance(t, str) and t.strip()}
    task_text = " ".join([*(contributions or []), *(metrics or [])]).strip()
    if not tech_lower and not task_text:
        return False

    if domain == "Computer Vision":
        return bool(tech_lower & _CV_TECH_LOWER) and bool(_CV_TASK_RE.search(task_text))
    if domain == "DevOps / CI/CD":
        return len(tech_lower & _DEVOPS_TECH_LOWER) >= 2 and bool(_DEVOPS_TASK_RE.search(task_text))
    if domain == "Generative AI":
        has_genai_gen_task = bool(_GENAI_GENERATION_TASK_RE.search(task_text))
        has_genai_any_task = has_genai_gen_task or bool(_GENAI_SHARED_TASK_RE.search(task_text))
        return (
            (bool(tech_lower & _GENAI_STRONG_TECH_LOWER) and has_genai_any_task)
            or (bool(tech_lower & _GENAI_SUPPORTING_TECH_LOWER) and has_genai_gen_task)
        )
    if domain == "Natural Language Processing (NLP)":
        return bool(tech_lower & _NLP_TECH_LOWER) and bool(
            _NLP_DISTINCT_TASK_RE.search(task_text) or _NLP_SHARED_TASK_RE.search(task_text)
        )
    if domain == "Full-Stack Web Development":
        return (
            bool(tech_lower & _FRONTEND_TECH_LOWER)
            and bool(tech_lower & _BACKEND_OR_DB_TECH_LOWER)
            and bool(_WEB_TASK_RE.search(task_text))
        )
    if domain == "Data Analytics / Business Intelligence":
        has_bi_tech = bool(tech_lower & _BI_DEDICATED_TECH_LOWER) or len(tech_lower & _BI_ANALYTICS_TECH_LOWER) >= 2
        return has_bi_tech and bool(_BI_TASK_RE.search(task_text))
    if domain == "Machine Learning":
        return bool(tech_lower & _ML_TECH_LOWER) and bool(_ML_TASK_RE.search(task_text))
    if domain == "Backend Development":
        return bool(tech_lower & _BACKEND_OR_DB_TECH_LOWER) and bool(_BACKEND_TASK_RE.search(task_text))
    if domain == "Frontend Development":
        return bool(tech_lower & _FRONTEND_TECH_LOWER) and bool(_FRONTEND_TASK_RE.search(task_text))
    if domain == "Web Development":
        return bool(tech_lower & (_FRONTEND_TECH_LOWER | _BACKEND_OR_DB_TECH_LOWER)) and bool(_WEB_TASK_RE.search(task_text))
    if domain == "Cloud Computing":
        return bool(tech_lower & _CLOUD_TECH_LOWER) and bool(_CLOUD_TASK_RE.search(task_text))
    if domain == "Deep Learning":
        return bool(tech_lower & _DEEP_LEARNING_TECH_LOWER) and bool(task_text)
    if domain == "Data Science":
        return bool(tech_lower & (_ML_TECH_LOWER | _BI_ANALYTICS_TECH_LOWER | _BI_VIZ_TECH_LOWER)) and bool(
            _ML_TASK_RE.search(task_text) or _BI_TASK_RE.search(task_text)
        )
    if domain == "Mobile Development":
        return bool(tech_lower & _MOBILE_TECH_LOWER) and bool(_MOBILE_TASK_RE.search(task_text))
    if domain == "Distributed Systems":
        return bool(tech_lower & _DISTRIBUTED_TECH_LOWER) and bool(_DISTRIBUTED_TASK_RE.search(task_text))
    if domain == "Embedded Systems":
        return bool(tech_lower & _EMBEDDED_TECH_LOWER) and bool(_EMBEDDED_TASK_RE.search(task_text))
    if domain == "Multi-Agent Systems":
        return bool(tech_lower & _MULTI_AGENT_TECH_LOWER) and bool(_MULTI_AGENT_TASK_RE.search(task_text))
    if domain == "Speech Processing":
        return bool(tech_lower & _SPEECH_TECH_LOWER) and bool(_SPEECH_TASK_RE.search(task_text))
    return False


def extract_projects(sections: dict[str, list[str]], *, infer_domain: bool = True) -> list[dict]:
    """Extract structured project entries from the Projects section without inventing details."""
    project_lines = sections.get('projects', [])
    if not project_lines:
        return []

    projects: list[dict] = []
    for project_name, block_lines in _split_project_blocks(project_lines):
        # Exclude standalone domain/category badges and URLs when associating skills with this project.
        skill_content_lines = [
            _PROJECT_URL_RE.sub('', ln).strip()
            for ln in block_lines
            if not _is_domain_or_link_line(_strip_bullet_prefix(ln))
        ]
        # Keep project title for identification, display, and boundary detection;
        # do not include title as technology evidence.
        skill_source_lines = [ln for ln in skill_content_lines if ln]
        all_block_skills = _extract_skills_from_lines(skill_source_lines)
        models_or_algorithms = [s for s in all_block_skills if s in _MODEL_OR_ALGORITHM_SKILLS]
        technologies = [s for s in all_block_skills if s not in _MODEL_OR_ALGORITHM_SKILLS]
        if project_name:
            title_models = [s for s in _extract_skills_from_lines([project_name]) if s in _MODEL_OR_ALGORITHM_SKILLS]
            if title_models:
                models_or_algorithms = _dedupe_skills(models_or_algorithms + title_models)

        desc_parts: list[str] = []
        features_or_contributions: list[str] = []
        reported_results: list[str] = []
        quantitative_details: list[str] = []
        project_domain: str | None = None
        has_explicit_domain_meta = False

        for raw in block_lines:
            is_bullet = bool(_BULLET_PREFIX_RE.match(raw))
            cleaned = _strip_bullet_prefix(raw)
            if not cleaned:
                continue
            if _PROJECT_META_LINE_RE.match(cleaned):
                dom_m = re.match(r'^domain\s*:\s*(.+)$', cleaned, re.IGNORECASE)
                if dom_m and dom_m.group(1).strip() and not has_explicit_domain_meta:
                    project_domain = dom_m.group(1).strip()
                    has_explicit_domain_meta = True
                res_m = re.match(r'^(?:results?|outcome|impact)\s*:\s*(.+)$', cleaned, re.IGNORECASE)
                if res_m and res_m.group(1).strip():
                    res_val = res_m.group(1).strip()
                    if _has_quantitative_metric_evidence(res_val):
                        reported_results.append(res_val)
                    else:
                        features_or_contributions.append(res_val)
                continue
            if _PROJECT_META_HEADING_ONLY_RE.match(cleaned) or _GENERIC_PROJECT_SUBTITLE_RE.match(cleaned):
                continue
            if _is_project_date_only_line(cleaned):
                continue
            if _is_domain_or_link_line(cleaned):
                if not project_domain:
                    subtitle_domain = _extract_standalone_domain_label(cleaned)
                    if subtitle_domain:
                        project_domain = subtitle_domain
                continue

            cleaned_no_url = _PROJECT_URL_RE.sub('', cleaned).strip()
            if not cleaned_no_url:
                continue
            if _is_delimited_project_skill_line(cleaned_no_url) or _is_mixed_subtitle_tech_line(cleaned_no_url):
                continue
            cleaned_no_url = _strip_leading_skill_stack(cleaned_no_url)

            for qm in _QUANTITATIVE_DETAIL_RE.finditer(cleaned_no_url):
                quantitative_details.append(qm.group(0).strip())

            contribs, res_items = _split_contribution_and_result(cleaned_no_url)
            if res_items or is_bullet:
                features_or_contributions.extend(contribs)
                reported_results.extend(res_items)
            else:
                desc_parts.append(cleaned_no_url)

        deduped_results = _dedupe_preserve_order(reported_results)
        result_keys = {r.lower() for r in deduped_results}
        deduped_features = [f for f in _dedupe_preserve_order(features_or_contributions) if f.lower() not in result_keys]
        description = ' '.join(desc_parts).strip()
        if description and not deduped_features and project_name:
            prose_sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', description) if s.strip()]
            if len(prose_sentences) > 1:
                description = prose_sentences[0]
                deduped_features = _dedupe_preserve_order(
                    [s.rstrip('.') for s in prose_sentences[1:] if s.lower() not in result_keys]
                )
        if not description:
            description = _build_concise_project_description(project_name, deduped_features, deduped_results)
        if infer_domain and not project_domain:
            project_domain = _infer_project_domain(
                technologies=technologies,
                models_or_algorithms=models_or_algorithms,
                description=description,
                contributions=deduped_features + deduped_results,
            )

        if not any([
            project_name,
            description,
            technologies,
            models_or_algorithms,
            deduped_features,
            deduped_results,
            quantitative_details,
        ]):
            continue

        projects.append({
            'project_name': project_name,
            'domain': project_domain,
            'description': description,
            'technologies': technologies,
            'models_or_algorithms': models_or_algorithms,
            'features_or_contributions': deduped_features,
            'reported_results': deduped_results,
            'quantitative_details': _dedupe_preserve_order(quantitative_details),
        })

    return projects


_CONTACT_EMAIL_RE = re.compile(r'(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+(?![\w-])')
_CONTACT_PHONE_RE = re.compile(
    r'(?<![\w])(?:'
    r'(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}'
    r'|(?:\+?91[\s.-]?|0)?[6-9]\d{4}[\s.-]?\d{5}'
    r'|\+\d{1,3}[\s.-]\(?\d{1,4}\)?(?:[\s.-]\d{2,5}){2,4}'
    r')(?![\w])'
)
_CONTACT_LINKEDIN_URL_RE = re.compile(
    r'\b(?:https?://)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9_.-]+/?',
    re.IGNORECASE,
)
_CONTACT_GITHUB_URL_RE = re.compile(
    r'\b(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/?(?=$|[\s|),;!?]|[?#])',
    re.IGNORECASE,
)
_CONTACT_LINKEDIN_LABEL_RE = re.compile(
    r'\bLinkedIn\s*:\s*(@?(?!https?://|www\.|linkedin\.com)[A-Za-z0-9_.-]+)',
    re.IGNORECASE,
)
_CONTACT_GITHUB_LABEL_RE = re.compile(
    r'\bGitHub\s*:\s*(@?(?!https?://|www\.|github\.com)[A-Za-z0-9_.-]+)',
    re.IGNORECASE,
)
_CONTACT_NAME_LABEL_RE = re.compile(
    r"\b(?:Name|Candidate)\s*:\s*([^\W\d_][^\W\d_’'-]*(?:\s+[^\W\d_][^\W\d_’'-]*){1,3})"
)
_CONTACT_PERSON_NAME_RE = re.compile(
    r"^[^\W\d_][^\W\d_’'-]*(?:\s+[^\W\d_][^\W\d_’'-]*){1,3}$"
)
_CONTACT_NON_NAME_WORDS = {
    'resume', 'curriculum vitae', 'cv', 'summary', 'profile', 'objective',
    'education', 'skills', 'experience', 'projects', 'certifications', 'contact',
    'contact details', 'contact information', 'personal details',
}
_CONTACT_LOCATION_LABEL_RE = re.compile(
    r'^(?:(?:Current|Permanent|Residential|Home|Mailing)\s+)?(?:Location|Address|City)\s*:\s*(.+)$',
    re.IGNORECASE,
)


def _is_likely_candidate_name(value: str) -> bool:
    return bool(
        _CONTACT_PERSON_NAME_RE.fullmatch(value)
        and all(word[0].isupper() for word in value.split())
    )


def _extract_candidate_contact_details(text: str) -> dict[str, str]:
    """Extract candidate contact details locally from unmasked resume text."""
    details = {
        'name': '',
        'email': '',
        'phone': '',
        'location': '',
        'linkedin': '',
        'github': '',
    }
    if not text:
        return details

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for line_index, line in enumerate(lines[:8]):
        cleaned = _HEADING_PREFIX_RE.sub('', line).strip()
        if cleaned.lower() in _ALL_SECTION_HEADERS_LOWER:
            break
        if not details['name']:
            lbl = _CONTACT_NAME_LABEL_RE.search(line)
            if lbl:
                details['name'] = lbl.group(1).strip()
            else:
                first_seg = line.split('|')[0].strip()
                if (
                    line_index == 0
                    and first_seg.lower() not in _CONTACT_NON_NAME_WORDS
                    and _is_likely_candidate_name(first_seg)
                    and not _BROAD_ROLE_KEYWORD_RE.search(first_seg)
                ):
                    details['name'] = first_seg
        if not details['location']:
            loc_lbl = _CONTACT_LOCATION_LABEL_RE.match(line)
            if loc_lbl:
                details['location'] = loc_lbl.group(1).strip()
            elif '|' in line:
                for seg in line.split('|'):
                    s = seg.strip()
                    if _LOCATION_LINE_RE.match(s) and not _CONTACT_EMAIL_RE.search(s) and not _CONTACT_PHONE_RE.search(s):
                        details['location'] = s
                        break
            elif _LOCATION_LINE_RE.match(line) and not _CONTACT_EMAIL_RE.search(line) and not _CONTACT_PHONE_RE.search(line):
                details['location'] = line

    email_m = _CONTACT_EMAIL_RE.search(text)
    if email_m:
        details['email'] = email_m.group(0).strip()

    phone_m = _CONTACT_PHONE_RE.search(text)
    if phone_m:
        details['phone'] = phone_m.group(0).strip()

    li_m = _CONTACT_LINKEDIN_URL_RE.search(text)
    if li_m:
        details['linkedin'] = li_m.group(0).strip().rstrip('/')
    else:
        li_lbl = _CONTACT_LINKEDIN_LABEL_RE.search('\n'.join(lines[:8]))
        if li_lbl:
            details['linkedin'] = li_lbl.group(1).strip().rstrip('/')

    gh_m = _CONTACT_GITHUB_URL_RE.search(text)
    if gh_m:
        details['github'] = f"https://github.com/{gh_m.group(1)}"
    else:
        gh_lbl = _CONTACT_GITHUB_LABEL_RE.search('\n'.join(lines[:8]))
        if gh_lbl:
            details['github'] = gh_lbl.group(1).strip().rstrip('/')

    return details


def analyze_resume(text: str) -> dict:
    """Validate resume content/emojis and return structured classification and skills."""
    validate_no_emojis(text)
    sections = validate_resume_content(text)
    contact = _extract_candidate_contact_details(text)
    candidate_category, graduation_year, experience_evidence = classify_candidate(sections, text=text)
    direct_skills = extract_direct_skills(sections)
    project_skills = extract_project_skills(sections)
    all_skills = _dedupe_skills(direct_skills + project_skills)
    projects = extract_projects(sections)
    employment_records = _extract_employment_records_locally(sections, text=text)
    education_records = _extract_education_records_locally(sections)
    top_skills = _select_top_five_skills(
        all_skills,
        sections=sections,
        projects=projects,
        employment_records=employment_records,
    )
    return {
        'validation_status': 'valid',
        'name': contact['name'],
        'email': contact['email'],
        'phone': contact['phone'],
        'location': contact['location'],
        'linkedin': contact['linkedin'],
        'github': contact['github'],
        'candidate_category': candidate_category,
        'graduation_year': graduation_year,
        'experience_evidence': experience_evidence,
        'direct_skills': direct_skills,
        'project_skills': project_skills,
        'all_skills': all_skills,
        'top_skills': top_skills,
        'projects': projects,
        'employment_records': employment_records,
        'education_records': education_records,
    }
