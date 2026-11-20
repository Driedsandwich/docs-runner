# Recorded run archive

GitHub Pages can publish this directory directly: **Settings → Pages → Deploy
from a branch → main → /docs**. `index.html` is the entry point; `.nojekyll`
disables Jekyll processing. No API server or build step on Pages is needed.

Regenerate from the repository root with Python's standard library:

```sh
python3 scripts/build_archive.py
python3 -m http.server 8000
# Open http://localhost:8000/docs/
```

Edit `scripts/archive/replay.js` or `scripts/archive/archive.css`, then rebuild.
The builder copies `app/static/app.js` and `app/static/styles.css` byte for byte,
adapts the original HTML, and copies the three `demo_docs` documents with local
stylesheet references. Generated files in `docs/` should be committed together
with their sources. The builder never writes evidence JSON or the video.

The sample buttons replay the first good, stale, and hostile reports in
`evidence/live-2026-11-03/`. Their original URL strings remain the selection keys;
the source link opens the bundled document. All eight reports from the live and
video sessions are indexed by ID and linked under “All reports”; “Recorded JSON”
opens the currently displayed report directly. If a report
contains `presentation.next_job_id`, the original UI can retrieve that saved ID.
The current hostile report has no such field; the fourth good report is linked
separately, without inventing a continuity claim.

The replay adapter is loaded before the original UI and handles the existing
fetch calls in the browser. Only the local manifest and saved JSON files are
fetched. EventSource is inert. Unknown URLs are rejected in the notice area,
without a network request. Archive copy is applied after UI updates, including
sample changes and evidence detail selection. A restrictive CSP also prohibits
external subresources. All page assets, evidence, source documents, and video
use relative references; the explicit Repo navigation link points to GitHub.
Following that link intentionally leaves the archive.

Browser validation (install Playwright separately from application dependencies):

```sh
python3 -m pip install playwright
python3 -m playwright install chromium
python3 scripts/validate_archive.py --output artifacts/archive
```

The validator starts a static server, opens `/docs/`, compares UI evidence with
the saved JSON at 1440 and 390 pixels, records network/console results, and saves
six screenshots. It requires no live deployment, credentials, or Docker.
