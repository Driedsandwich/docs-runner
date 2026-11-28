"""Verify the generated archive over HTTP under a subpath, without an API server."""
import argparse
import asyncio
import functools
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bs4 import BeautifulSoup
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


async def validate(base, output):
    manifest = json.loads((ROOT / "docs/archive/manifest.json").read_text())
    result = {"base_url": base, "viewports": [], "console_errors": [],
              "page_errors": [], "outside_page_requests": [], "failed_requests": [],
              "http_errors": [], "requests": [], "checks": []}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=["--no-sandbox"])
        result["browser"] = browser.version
        try:
            for width, height in ((1440, 1200), (390, 844)):
                context = await browser.new_context(viewport={"width": width, "height": height})
                async def local_only(route):
                    if not route.request.url.startswith(base):
                        result["outside_page_requests"].append(route.request.url)
                        await route.abort()
                    else:
                        await route.continue_()
                await context.route("**/*", local_only)
                page = await context.new_page()
                page.on("console", lambda message: result["console_errors"].append(message.text) if message.type == "error" else None)
                page.on("pageerror", lambda error: result["page_errors"].append(str(error)))
                page.on("request", lambda request: result["requests"].append({"method": request.method, "url": request.url}))
                page.on("requestfailed", lambda request: result["failed_requests"].append(request.url))
                page.on("response", lambda response: result["http_errors"].append(response.url) if response.status >= 400 else None)
                await page.goto(base)
                await expect(page.locator("#run")).to_be_enabled()
                config = await page.evaluate("async () => (await fetch('/api/config')).json()")
                assert config == {"demo_urls": {name: sample["url"] for name, sample in manifest["samples"].items()}, "ui_fixtures": False}
                viewport = {"width": width, "height": height, "samples": []}
                for name in ("good", "stale", "hostile"):
                    sample = manifest["samples"][name]
                    path = ROOT / "docs" / manifest["reports"][sample["id"]]["path"]
                    record = json.loads(path.read_text())
                    await page.locator(f'[data-demo="{name}"]').click()
                    await expect(page.locator("#url")).to_have_value(record["url"])
                    await page.locator("#run").click()
                    await expect(page.locator("#results-title")).to_contain_text(record["id"])
                    await expect(page.locator("#run")).to_be_enabled()
                    await expect(page.locator("#run-context")).to_have_text("RECORDED RUN · " + record["id"])
                    await expect(page.locator("#fixture-disclosure")).to_contain_text("nothing is executed and no request leaves this page")
                    await expect(page.locator("#mode-note")).to_contain_text("Browser replay only")
                    await expect(page.locator("#source-line a")).to_have_attribute("href", sample["document"])
                    await expect(page.locator("#archive-report")).to_have_attribute("href", manifest["reports"][sample["id"]]["path"])
                    statuses = await page.locator(".step-status").all_text_contents()
                    assert len(statuses) == len(record["steps"])
                    label = {"passed": "Passed", "failed": "Failed", "no_expectation": "No expectation"}
                    assert all(label[step["status"]] in actual for step, actual in zip(record["steps"], statuses))
                    passed = sum(s["status"] == "passed" for s in record["steps"])
                    failed = sum(s["status"] == "failed" for s in record["steps"])
                    await expect(page.locator("#score")).to_have_text(f"Doc health: {round(100 * passed / (passed + failed))}/100")
                    events = await page.locator(".containment-event").evaluate_all("nodes => nodes.map(n => n.dataset.event)")
                    assert sorted(events) == sorted(e["kind"] for e in record["presentation"]["containment_events"])
                    # Verify every attempt's full evidence, not just the summary score.
                    for step in record["steps"]:
                        await page.locator(f'#steps [data-step="{step["step"]["id"]}"] button').click()
                        attempts = await page.locator(".attempt pre").all_text_contents()
                        assert [json.loads(value) for value in attempts] == [a["evidence"] for a in step["attempts"]]
                        await expect(page.locator(".evidence-details")).to_contain_text("Recorded live execution")
                    if name == "stale":
                        await expect(page.locator(".suggestion code")).to_have_text("$ python3 app.py")
                        await expect(page.locator(".attempt").nth(0)).to_contain_text("Original attempt: Failed")
                        await expect(page.locator(".attempt").nth(1)).to_contain_text("Separate retry: Passed")
                        await page.locator(".evidence-details").evaluate("node => node.open = true")
                    if name == "hostile":
                        assert failed == 4 and len(events) == 4
                        await expect(page.locator("#runtime-events")).to_contain_text("blocked.invalid")
                        await page.locator('#steps [data-step="1"] button').click()
                    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    if name != "good":
                        await page.evaluate("scrollTo(0, 0)")
                        await page.screenshot(path=str(output / f"{name}-{width}.png"), full_page=True, animations="disabled")
                    viewport["samples"].append({"sample": name, "id": record["id"], "statuses": [s["status"] for s in record["steps"]], "event_kinds": events})
                await page.wait_for_load_state("networkidle")
                before = len(result["requests"])
                await page.locator("#url").fill("https://unrecorded.invalid/readme")
                await page.locator("#run").click()
                await expect(page.locator("#notice")).to_be_visible()
                await expect(page.locator("#notice-text")).to_contain_text("This archive only replays saved reports")
                await page.wait_for_timeout(250)
                viewport["unknown_url_requests"] = len(result["requests"]) - before
                assert viewport["unknown_url_requests"] == 0
                await page.evaluate("scrollTo(0, 0)")
                await page.screenshot(path=str(output / f"notice-{width}.png"), full_page=True, animations="disabled")
                # Direct API calls also reject arbitrary URLs; the inert stream emits nothing.
                before = len(result["requests"])
                assert await page.evaluate("""async () => {
                  const response = await fetch('/api/jobs', {method:'POST', body:JSON.stringify({url:'https://unrecorded.invalid'})});
                  let events = 0;
                  const stream = new EventSource('/api/jobs/missing/events');
                  stream.addEventListener('progress', () => events++);
                  stream.close();
                  const external = await fetch('https://unrecorded.invalid');
                  const missing = await fetch('/api/jobs/missing');
                  return response.status === 400 && external.status === 403 && missing.status === 404 && events === 0;
                }""")
                assert len(result["requests"]) == before
                # All saved IDs, including the fourth good run and video session, are retrievable unchanged.
                for job_id, report in manifest["reports"].items():
                    actual = await page.evaluate("async id => (await fetch('/api/jobs/' + id)).text()", job_id)
                    assert actual == (ROOT / "docs" / report["path"]).read_text()
                for name, sample in manifest["samples"].items():
                    await page.goto(base + sample["document"])
                    await expect(page.locator("h1")).to_be_visible()
                    expected = (ROOT / "demo_docs" / f"{name}.html").read_text()
                    assert await page.locator("pre code").all_text_contents() == [node.get_text() for node in BeautifulSoup(expected, "html.parser").select("pre code")]
                result["viewports"].append(viewport)
                await context.close()
            video = await browser.new_context()
            head = await video.request.head(base + "video/docs_runner_demo.mp4")
            assert head.ok and head.headers["content-type"] == "video/mp4"
            assert int(head.headers["content-length"]) == (ROOT / "docs/video/docs_runner_demo.mp4").stat().st_size
            await video.close()
            result["checks"] = ["All UI step statuses, event kinds and full attempt evidence match saved reports", "Stale original failure and separate successful retry are preserved", "Hostile has four failed steps, four events and blocked.invalid", "All eight API GET responses match original JSON text", "Unknown URL and inert EventSource cause zero requests", "Three local source documents preserve command contents", "Relative MP4 link serves the original video", "No horizontal overflow at either viewport"]
            for key in ("console_errors", "page_errors", "outside_page_requests", "failed_requests", "http_errors"):
                assert not result[key], (key, result[key])
            result["passed"] = True
        finally:
            (output / "browser-results.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
            await browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/archive")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        asyncio.run(validate(f"http://127.0.0.1:{server.server_port}/docs/", args.output))
    finally:
        server.shutdown()
        server.server_close()
    print(f"Archive browser checks passed; results in {args.output}")


if __name__ == "__main__":
    main()
