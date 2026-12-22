import os
# Disable SQLAlchemy C-extensions to avoid Windows Application Control / AppLocker DLL blocks
os.environ["DISABLE_SQLALCHEMY_CEXT"] = "1"

# Load .env before any internal import so every service receives the variables
# regardless of which module is imported first (e.g. in tests or serverless cold-starts).
from dotenv import load_dotenv
load_dotenv()

from pathlib import Path
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, Response, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from database import engine, Base, init_db
from routers import career, auth, race, interview
from data.seo_catalog import JOB_PAGES, ROADMAP_PAGES
from data.answer_pages import ANSWER_PAGES, LAST_UPDATED as ANSWER_LAST_UPDATED
import time
from collections import defaultdict
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# Initialize tables and apply schema migrations safely
try:
    init_db()
except Exception as e:
    print(f"Database initialization notice: {e}")

app = FastAPI(title="CareerBot AI - Executive Talent & Career Intelligence")
# Guard against Vercel _vendor/fastapi _native_telemetry TypeError with opentelemetry
if hasattr(app, "_native_telemetry"):
    app._native_telemetry = None

# 1. CORS Middleware - restrict to production domain and local development
ALLOWED_ORIGINS = [
    "https://hirekrkedekho.in",
    "https://www.hirekrkedekho.in",
    "http://localhost:8000",
    "http://127.0.0.1:8000"
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# 2. IP-based Rate Limiter (Token bucket per minute)
# shortcut: in-process dict is a no-op on Vercel (new process per request); upgrade to Redis/Supabase counter for real serverless rate limiting.
# 60 req/min for general API, 20 req/min for heavy AI / chat endpoints
RATE_LIMIT_STORE = defaultdict(list)
RATE_LIMITS = {
    "/chat": 20,
    "/auth/google": 15,
    "/race/start": 15,
    "/race/answer": 60,
}
PUBLIC_PAGE_PATHS = {"/", "/about", "/careers", "/consultation", "/hira", "/contact", "/privacy-policy", "/terms", "/race/leaderboard/page"}

@app.middleware("http")
async def security_and_ratelimit_middleware(request: Request, call_next):
    host = request.headers.get("host", "").split(":")[0].lower()
    if host in {"hirekrkedekho.in", "hirekrkedekho.com", "www.hirekrkedekho.com", "hirekrkedekho.vercel.app"}:
        target = f"https://www.hirekrkedekho.in{request.url.path}"
        if request.url.query:
            target += f"?{request.url.query}"
        return RedirectResponse(target, status_code=301)

    client_ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "unknown").split(",")[0].strip()
    path = request.url.path

    # Apply rate limiting to sensitive routes
    limit = RATE_LIMITS.get(path)
    if limit:
        now = time.time()
        window_start = now - 60
        # Clean timestamps older than 60 seconds
        RATE_LIMIT_STORE[client_ip] = [t for t in RATE_LIMIT_STORE[client_ip] if t > window_start]
        if len(RATE_LIMIT_STORE[client_ip]) >= limit:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please slow down and try again shortly."}
            )
        RATE_LIMIT_STORE[client_ip].append(now)

    response = await call_next(request)

    # 3. Security Headers
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if path.startswith("/static/"):
        response.headers["Cache-Control"] = "public, max-age=86400, stale-while-revalidate=604800"
    elif request.method == "GET" and (path in PUBLIC_PAGE_PATHS or path.startswith(("/jobs/", "/roadmap/", "/roadmaps/", "/guides/"))):
        response.headers["Cache-Control"] = "public, max-age=0, must-revalidate"
        response.headers["CDN-Cache-Control"] = "public, s-maxage=3600, stale-while-revalidate=86400"
    elif path.startswith("/race/admin"):
        response.headers["Cache-Control"] = "no-store"
    return response

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
INDEX_HTML_PATH = TEMPLATES_DIR / "index.html"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

if STATIC_DIR.exists():
    try:
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    except Exception:
        pass

app.include_router(auth.router)
app.include_router(career.router)
app.include_router(race.router)
app.include_router(interview.router)

@app.get("/", response_class=HTMLResponse)
def home():
    if INDEX_HTML_PATH.exists():
        return HTMLResponse(content=INDEX_HTML_PATH.read_text(encoding="utf-8"), status_code=200)
    return HTMLResponse(content="<h1>CareerBot is operational</h1>", status_code=200)


@app.get("/race/admin", response_class=HTMLResponse)
def race_admin():
    path = TEMPLATES_DIR / "race_admin.html"
    return HTMLResponse(content=path.read_text(encoding="utf-8"), status_code=200)

@app.get("/race/leaderboard/page", response_class=HTMLResponse)
def race_leaderboard_page():
    path = TEMPLATES_DIR / "race_leaderboard.html"
    return HTMLResponse(content=path.read_text(encoding="utf-8"), status_code=200)

@app.get("/careers", response_class=HTMLResponse)
def careers_page():
    path = TEMPLATES_DIR / "careers.html"
    return HTMLResponse(content=path.read_text(encoding="utf-8"), status_code=200)

@app.get("/hira", response_class=HTMLResponse)
def hira_landing():
    return HTMLResponse(content=(TEMPLATES_DIR / "hira.html").read_text(encoding="utf-8"), status_code=200)

# Mock interview is not available in production; uncomment for local development.
# @app.get("/mock-interview", response_class=HTMLResponse)
# def mock_interview_page():
#     return HTMLResponse(content=(TEMPLATES_DIR / "mockinterview.html").read_text(encoding="utf-8"), status_code=200)

@app.get("/consultation", response_class=HTMLResponse)
def consultation():
    path = TEMPLATES_DIR / "consultation.html"
    if path.exists():
        return HTMLResponse(content=path.read_text(encoding="utf-8"), status_code=200)
    if INDEX_HTML_PATH.exists():
        content = INDEX_HTML_PATH.read_text(encoding="utf-8")
        compatibility_nodes = (
            '<div hidden><div id="resume_direct_skills"></div>'
            '<div id="resume_project_skills"></div></div>'
        )
        content = content.replace("</body>", compatibility_nodes + "</body>", 1)
        return HTMLResponse(content=content, status_code=200)
    return HTMLResponse(content="<h1>CareerBot consultation is unavailable</h1>", status_code=404)

@app.get("/privacy-policy", response_class=HTMLResponse)
def privacy_policy_page():
    path = TEMPLATES_DIR / "privacy_policy.html"
    return HTMLResponse(content=path.read_text(encoding="utf-8"), status_code=200)

@app.get("/about", response_class=HTMLResponse)
def about_page():
    path = TEMPLATES_DIR / "about.html"
    return HTMLResponse(content=path.read_text(encoding="utf-8"), status_code=200)

@app.get("/contact", response_class=HTMLResponse)
def contact_page():
    path = TEMPLATES_DIR / "contact.html"
    return HTMLResponse(content=path.read_text(encoding="utf-8"), status_code=200)

@app.get("/terms", response_class=HTMLResponse)
def terms_page():
    path = TEMPLATES_DIR / "terms.html"
    return HTMLResponse(content=path.read_text(encoding="utf-8"), status_code=200)

@app.get("/jobs/{slug}", response_class=HTMLResponse)
def job_landing_page(request: Request, slug: str):
    page_data = JOB_PAGES.get(slug)
    if not page_data:
        raise HTTPException(status_code=404, detail="Role page not found")
    return templates.TemplateResponse(request=request, name="job_landing.html", context={"page": page_data, "slug": slug})

@app.get("/roadmap/{slug}", response_class=HTMLResponse)
def roadmap_landing_page(request: Request, slug: str):
    page_data = ROADMAP_PAGES.get(slug)
    if not page_data:
        raise HTTPException(status_code=404, detail="Roadmap page not found")
    return templates.TemplateResponse(request=request, name="roadmap_landing.html", context={"page": page_data, "slug": slug})

@app.get("/roadmaps/{slug}", response_class=HTMLResponse)
def answer_roadmap_page(request: Request, slug: str):
    page_data = ANSWER_PAGES["roadmaps"].get(slug)
    if not page_data:
        raise HTTPException(status_code=404, detail="Roadmap page not found")
    return templates.TemplateResponse(
        request=request,
        name="answer_page.html",
        context={"page": page_data, "canonical_url": f"https://www.hirekrkedekho.in/roadmaps/{slug}", "last_updated": ANSWER_LAST_UPDATED},
    )

@app.get("/guides/{slug}", response_class=HTMLResponse)
def answer_guide_page(request: Request, slug: str):
    page_data = ANSWER_PAGES["guides"].get(slug)
    if not page_data:
        raise HTTPException(status_code=404, detail="Guide page not found")
    return templates.TemplateResponse(
        request=request,
        name="answer_page.html",
        context={"page": page_data, "canonical_url": f"https://www.hirekrkedekho.in/guides/{slug}", "last_updated": ANSWER_LAST_UPDATED},
    )

@app.get("/google8fd8ddad5942b8be.html", response_class=HTMLResponse)
def google_verification():
    return HTMLResponse(content="google-site-verification: google8fd8ddad5942b8be.html", status_code=200)

@app.get("/BingSiteAuth.xml", response_class=Response)
def bing_verification():
    path = BASE_DIR / "BingSiteAuth.xml"
    return Response(content=path.read_text(encoding="utf-8"), media_type="application/xml")

@app.get("/f40ca366b5ce4040a8b48c61604b0760.txt", response_class=Response)
def indexnow_key():
    return Response(content="f40ca366b5ce4040a8b48c61604b0760", media_type="text/plain")

@app.get("/robots.txt", response_class=Response)
def robots_txt():
    path = STATIC_DIR / "robots.txt"
    return Response(content=path.read_text(encoding="utf-8"), media_type="text/plain")

@app.get("/sitemap.xml", response_class=Response)
def sitemap_xml():
    path = STATIC_DIR / "sitemap.xml"
    return Response(content=path.read_text(encoding="utf-8"), media_type="application/xml")

@app.get("/llms.txt", response_class=Response)
def llms_txt():
    path = STATIC_DIR / "llms.txt"
    return Response(content=path.read_text(encoding="utf-8"), media_type="text/plain; charset=utf-8")

@app.on_event("startup")
async def start_periodic_retention_scheduler():
    """Periodic retention cleanup scheduler running in background every 12 hours."""
    import asyncio
    async def periodic_cleanup():
        while True:
            try:
                await asyncio.sleep(12 * 3600)  # Run every 12 hours
                from services.response_cache import cleanup_expired_conversations
                from database import SessionLocal
                db = SessionLocal()
                try:
                    cleanup_expired_conversations(db)
                    from services.race_service import cleanup_expired_race_data
                    cleanup_expired_race_data(db, retention_days=7)
                finally:
                    db.close()
            except Exception as exc:
                print(f"Background retention scheduler notice: {exc}")
    asyncio.create_task(periodic_cleanup())

@app.get("/health")
def health():
    return {"status": "ok"}
