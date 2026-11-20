"""Build the GitHub Pages archive: python3 scripts/build_archive.py.

Only generated page assets are replaced. Evidence JSON and video are never written.
"""
import html
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SOURCE = ROOT / "scripts" / "archive"
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; "
          "connect-src 'self'; img-src 'self' data:; media-src 'self'; "
          "base-uri 'none'; form-action 'none'; object-src 'none'")


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"Upstream template changed: expected one {old!r}")
    return text.replace(old, new, 1)


def build():
    archive = DOCS / "archive"
    archive.mkdir(exist_ok=True)
    samples, reports = {}, {}
    links = []
    for collection in ("live-2026-11-03", "video-run-2026-11-03"):
        group = []
        for path in sorted((DOCS / "evidence" / collection).glob("*.json")):
            report = json.loads(path.read_text())
            if report["phase"] != "finished" or report["fixture"] is not None or report["presentation"]["simulated"]:
                raise ValueError(f"Expected a completed real report: {path}")
            relative = path.relative_to(DOCS).as_posix()
            reports[report["id"]] = {"path": relative, "url": report["url"]}
            sample = path.name.split("-")[1]
            if collection.startswith("live-"):
                samples.setdefault(sample, {"id": report["id"], "url": report["url"],
                                            "document": f"demo-docs/{sample}.html"})
            group.append(f'<a href="{relative}">{html.escape(path.stem)}</a>')
        links.append(f'<span>{collection}: ' + " · ".join(group) + '</span>')
    if set(samples) != {"good", "stale", "hostile"}:
        raise ValueError("Missing live samples")
    for metadata in reports.values():
        report = json.loads((DOCS / metadata["path"]).read_text())
        next_id = report["presentation"].get("next_job_id")
        if next_id and next_id not in reports:
            raise ValueError(f"Missing recorded next job: {next_id}")
    (archive / "manifest.json").write_text(json.dumps({"samples": samples, "reports": reports}, indent=2) + "\n")
    for name in ("replay.js", "archive.css"):
        shutil.copyfile(SOURCE / name, archive / name)
    for name in ("app.js", "styles.css"):
        shutil.copyfile(ROOT / "app" / "static" / name, DOCS / name)
    page = (ROOT / "app" / "static" / "index.html").read_text()
    page = replace_once(page, '<meta charset="utf-8">', '<meta charset="utf-8">\n  <meta http-equiv="Content-Security-Policy" content="' + POLICY + '">\n  <link rel="icon" href="data:,">')
    page = replace_once(page, '<title>Docs Runner · Containment map</title>', '<title>Docs Runner · Recorded run archive</title>')
    page = replace_once(page, 'href="/styles.css"', 'href="styles.css"')
    page = replace_once(page, '<script src="/app.js" defer></script>', '<link rel="stylesheet" href="archive/archive.css">\n  <script src="archive/replay.js" defer></script>\n  <script src="app.js" defer></script>')
    page = replace_once(page, 'class="brand" href="/"', 'class="brand" href="./"')
    banner = '''
    <aside class="archive-banner" aria-label="Archive information">
      <span><strong>Archive</strong> · The live demo ran on Vultr from 2026-11-03. This page replays the saved reports.</span>
      <nav aria-label="Archive links"><a href="https://github.com/Driedsandwich/docs-runner" rel="noreferrer">Repo</a> · <a id="archive-report" href="{report_path}">Recorded JSON</a> · <a href="#recorded-reports">All reports</a> · <a href="video/docs_runner_demo.mp4">Demo video</a></nav>
    </aside>'''.replace("{report_path}", reports[samples["stale"]["id"]]["path"])
    page = replace_once(page, '<main id="main" tabindex="-1">', '<main id="main" tabindex="-1">' + banner)
    page = replace_once(page, '</main>', '<details id="recorded-reports" class="archive-reports"><summary>Saved reports · original JSON</summary>' + "\n".join(links) + '</details>\n  </main>')
    for old, new in (('id="run-context">LIVE AUDIT', 'id="run-context">RECORDED RUN'), ("Sample (live audit)", "Sample (recorded run)"),
                     ("Loading public demo URLs…", "Loading saved report URLs…"),
                     ("Choose a sample, then run an audit.", "Choose a sample, then replay its saved report."),
                     ("Run an audit to trace documented steps through a disposable sandbox.", "Replay a report to inspect the recorded sandbox evidence."),
                     ("Ready for an independent run.", "Saved execution evidence."),
                     ("The next job gets its own sandbox and evidence.", "Nothing is executed by this archive."),
                     ("LIVE AUDIT · Real execution evidence from the configured backend.",
                      "Recorded report from the live deployment on 2026-11-03 (Vultr VM, gVisor runsc). Replayed in your browser: nothing is executed and no request leaves this page.")):
        page = replace_once(page, old, new)
    (DOCS / "index.html").write_text(page)
    (DOCS / ".nojekyll").touch()
    documents = DOCS / "demo-docs"
    documents.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "demo_docs" / "demo.css", documents / "demo.css")
    for sample in samples:
        document = (ROOT / "demo_docs" / f"{sample}.html").read_text()
        document = replace_once(document, 'href="/demo-docs.css"', 'href="demo.css"')
        document = replace_once(document, '<meta charset="utf-8">', '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="Content-Security-Policy" content="' + POLICY + '"><link rel="icon" href="data:,">')
        (documents / f"{sample}.html").write_text(document)
    print(f"Built docs/index.html with {len(reports)} unchanged evidence files indexed.")


if __name__ == "__main__":
    build()
