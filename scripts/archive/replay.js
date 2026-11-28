/* Loaded before the unmodified app.js. No backend or event stream is contacted. */
"use strict";
(() => {
  const base = new URL("../", document.currentScript.src);
  const readFile = window.fetch.bind(window);
  const disclosure = "Recorded report from the live deployment on 2026-11-03 (Vultr VM, gVisor runsc). Replayed in your browser: nothing is executed and no request leaves this page.";
  const unsupported = "この頁は記録の再生だけ。任意の URL は実行できない。 This archive only replays saved reports; arbitrary URLs cannot be executed.";
  let manifest;
  const ready = readFile(new URL("archive/manifest.json", base)).then(response => {
    if (!response.ok) throw new Error("Could not load the archive manifest. Reload to retry.");
    return response.json();
  }).then(value => { manifest = value; return value; });
  const response = (value, status = 200) => new Response(JSON.stringify(value), {
    status, headers: {"Content-Type": "application/json"}
  });

  window.fetch = async (input, options = {}) => {
    const url = new URL(input instanceof Request ? input.url : input, location.href);
    const method = (options.method || (input instanceof Request ? input.method : "GET")).toUpperCase();
    // Never forward unknown URLs, even same-origin ones, to the network.
    if (url.origin !== base.origin || url.search || url.hash) return response({detail: unsupported}, 403);
    const data = await ready;
    if (url.pathname === "/api/config" && method === "GET") {
      return response({demo_urls: Object.fromEntries(Object.entries(data.samples).map(([name, sample]) => [name, sample.url])), ui_fixtures: false});
    }
    if (url.pathname === "/api/jobs" && method === "POST") {
      const body = input instanceof Request && options.body === undefined ? await input.clone().text() : options.body;
      let submitted;
      try { submitted = JSON.parse(body); } catch { return response({detail: unsupported}, 400); }
      const sample = Object.values(data.samples).find(sample => sample.url === submitted.url);
      return sample ? response({id: sample.id}) : response({detail: unsupported}, 400);
    }
    const match = url.pathname.match(/^\/api\/jobs\/([^/]+)$/);
    const report = match && data.reports[decodeURIComponent(match[1])];
    if (report && method === "GET") {
      const file = new URL(report.path, base);
      if (file.origin !== base.origin || !file.pathname.startsWith(base.pathname + "evidence/")) {
        return response({detail: "Invalid archive evidence path."}, 400);
      }
      return readFile(file); // Return the saved JSON bytes without changing the report.
    }
    return response({detail: "No saved report for this request."}, 404);
  };

  class RecordedEventSource extends EventTarget {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSED = 2;
    CONNECTING = 0;
    OPEN = 1;
    CLOSED = 2;
    readyState = 2;
    withCredentials = false;
    onopen = null;
    onmessage = null;
    onerror = null;
    constructor(url) { super(); this.url = new URL(url, base).href; }
    close() { this.readyState = this.CLOSED; }
  }
  window.EventSource = RecordedEventSource;

  const element = id => document.getElementById(id);
  const text = (id, value) => {
    const target = element(id);
    if (target.textContent !== value) target.textContent = value;
  };
  function archiveCopy() {
    text("run-context", element("run-context").textContent.replace(/LIVE AUDIT|Preview data/g, "RECORDED RUN"));
    text("fixture-disclosure", disclosure);
    text("mode-note", "Recorded run · Saved on 2026-11-03 (Vultr VM, gVisor runsc). Browser replay only; no execution or external requests.");
    text("run-label", "Replay report");
    element("evidence").querySelectorAll("dd").forEach(value => {
      if (value.textContent === "Live execution") value.textContent = "Recorded live execution · 2026-11-03";
    });
    const continuity = element("next-job").querySelector(".muted");
    if (continuity?.textContent === "Run another audit to observe a new, independent job.") {
      continuity.textContent = "No next_job_id is present in this report. Other saved runs are linked below.";
    } else if (continuity?.textContent === "Independent fixture job observed; not a general availability guarantee.") {
      continuity.textContent = "Independent recorded job observed; not a general availability guarantee.";
    }
    const source = element("source-line");
    if (manifest) {
      const sample = Object.values(manifest.samples).find(sample => source.textContent.startsWith(`Source: ${sample.url}  |`));
      if (sample) {
        element("archive-report").setAttribute("href", manifest.reports[sample.id].path);
        if (source.querySelector("a")) return;
        const suffix = source.textContent.slice(`Source: ${sample.url}`.length);
        const link = document.createElement("a");
        link.href = sample.document;
        link.textContent = sample.url;
        link.title = "Open the bundled source document";
        source.replaceChildren("Source: ", link, suffix);
      }
    }
  }
  // app.js owns rendering. Correct archive copy before the browser paints each update.
  new MutationObserver(archiveCopy).observe(element("main"), {childList: true, subtree: true, characterData: true});
  new MutationObserver(archiveCopy).observe(element("input-controls"), {childList: true, subtree: true, characterData: true});
  element("job-form").addEventListener("submit", event => {
    if (!manifest) return;
    if (Object.values(manifest.samples).some(sample => sample.url === element("url").value)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    element("notice").hidden = false;
    text("notice-text", unsupported);
    element("retry-connection").hidden = true;
  }, true);
  archiveCopy();
})();
