---
name: hirekrkedekho-seo
description: Stack-specific SEO, AEO, and programmatic landing-page checklist for HireKrkeDekho (FastAPI + Jinja2 + vanilla JS + Vercel).
---

# HireKrkeDekho SEO & Marketing Skill

## Stack Map
- **Routes**: `app.py` (`/`, `/consultation`, `/about`, `/careers`, `/contact`, `/privacy-policy`, `/terms`, `/jobs/{slug}`, `/roadmap/{slug}`, `/race/leaderboard/page`, `/sitemap.xml`, `/robots.txt`, `/llms.txt`)
- **Programmatic SEO Catalog**: `data/seo_catalog.py` (`JOB_PAGES`, `ROADMAP_PAGES`)
- **Templates**: `templates/index.html`, `templates/job_landing.html`, `templates/roadmap_landing.html`, `templates/about.html`, `templates/careers.html`, `templates/consultation.html`
- **Discovery**: `static/sitemap.xml`, `static/robots.txt`, `static/llms.txt`

## Rules for Every SEO/Landing Page Change
1. **Canonical & Domain**: Always use `https://www.hirekrkedekho.in/...` consistently across `<link rel="canonical">`, `og:url`, `sitemap.xml`, and JSON-LD `@id`.
2. **Entity Graph (`@graph`)**:
   - Full `Organization` (`@id: https://www.hirekrkedekho.in/#organization`, with `alternateName` + `founder` M Selvavijay) and `WebSite` (`@id: https://www.hirekrkedekho.in/#website`) live on `templates/index.html`.
   - All other pages emit `WebPage` + `BreadcrumbList` referencing `#website` and `#organization`.
3. **Parity**: Never add JSON-LD fields (address, phone, salary, FAQs) that are not visibly rendered on the page.
4. **Programmatic Pages**: When adding a slug to `JOB_PAGES` or `ROADMAP_PAGES` in `data/seo_catalog.py`, also add its URL to `static/sitemap.xml` and `static/llms.txt`.
5. **Performance**: Keep `app.js` `defer`, hero images in `.webp` with `<link rel="preload">`, and zero render-blocking scripts.
