"""Optional real-browser smoke test. Run with the project virtual environment."""

import os
import json
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HARNESS = """<!doctype html><html><body data-result="pending">
<iframe id="app" src="/"></iframe>
<script>
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function check() {
  const win = document.getElementById("app").contentWindow;
  const doc = win.document;
  const waitFor = async predicate => {
    for (let i = 0; i < 100; i++) {
      if (predicate()) return;
      await sleep(100);
    }
    throw new Error("Timed out waiting for dashboard");
  };
  await waitFor(() => typeof win.switchTab === "function");
  win.switchTab("enquiries");
  const body = doc.getElementById("enquiries-tbody");
  const input = doc.getElementById("enquiry-search-input");
  const category = doc.getElementById("enquiry-filter-category");
  const search = value => {
    input.value = value;
    input.dispatchEvent(new win.Event("input", {bubbles: true}));
  };
  await waitFor(() => body.textContent.includes("ENQ-20261224-692D04") && body.textContent.includes("ENQ-OTHER"));
  search("INVALID-TICKET-123");
  await waitFor(() => body.textContent.includes("No matching enquiries found"));
  search("692d04");
  await waitFor(() => body.textContent.includes("ENQ-20261224-692D04") && !body.textContent.includes("ENQ-OTHER"));
  category.value = "Sales";
  category.dispatchEvent(new win.Event("change", {bubbles: true}));
  await waitFor(() => body.textContent.includes("No matching enquiries found"));
  search("");
  await waitFor(() => body.textContent.includes("ENQ-OTHER") && !body.textContent.includes("692D04"));
  category.value = "";
  category.dispatchEvent(new win.Event("change", {bubbles: true}));
  await waitFor(() => body.textContent.includes("ENQ-20261224-692D04") && body.textContent.includes("ENQ-OTHER"));
  const records = await (await win.fetch("/api/enquiries?limit=500")).json();
  if (!records.every(r => body.textContent.includes(r.enquiry_id))) throw new Error("Ledger differs from API");
  await win.viewStoredTrace("ENQ-20261224-692D04");
  if (doc.getElementById("trace-modal").hidden) throw new Error("Trace did not open");
  win.closeTraceModal();
  win.switchTab("chat");
  doc.getElementById("user-name").value = "Browser Test";
  doc.getElementById("user-email").value = "browser@example.com";
  const originalFetch = win.fetch.bind(win);
  const submissions = [];
  win.fetch = (url, options) => {
    if (url === "/api/chat") submissions.push(JSON.parse(options.body));
    return originalFetch(url, options);
  };
  const samples = {sales: "Show me your pricing plans.", support: "My dashboard is slow.",
    billing: "I was charged twice.", complaint: "I want to speak to a manager.",
    multi: "I cannot log in and I was charged twice."};
  const clickSample = async sample => {
    const button = doc.querySelector(`[data-sample="${sample}"]`);
    const count = submissions.length;
    button.click();
    button.dispatchEvent(new win.MouseEvent("click", {bubbles: true, detail: 2}));
    await waitFor(() => !doc.getElementById("chat-send-btn").disabled);
    if (submissions.length !== count + 1 || submissions[count].message !== samples[sample] ||
        doc.getElementById("pipeline-status-text").textContent.includes("failed") ||
        doc.getElementById("pipeline-status-text").textContent.includes("Recoverable")) throw new Error("Quick enquiry failed");
    if (new URLSearchParams(location.search).has("fallback") &&
        !doc.getElementById("pipeline-status-text").textContent.includes("LOCAL FALLBACK"))
      throw new Error("Fallback label missing");
  };
  for (const sample of Object.keys(samples)) {
    await clickSample(sample);
  }
  doc.getElementById("chat-input").value = "Thanks";
  await win.handleChatSubmit({preventDefault() {}});
  win.startNewChat();
  if (doc.getElementById("trace-enquiry-id").textContent !== "READY") throw new Error("New chat failed");
  await clickSample("support");
  document.getElementById("app").style.width = "600px";
  if (!doc.getElementById("quick-queries").getBoundingClientRect().width ||
      !doc.getElementById("chat-form").getBoundingClientRect().width) throw new Error("Responsive chat missing");
  win.switchTab("escalations");
  await waitFor(() => !doc.getElementById("escalations-list").textContent.includes("Loading escalation queue"));
  const escalations = await (await win.fetch("/api/escalations?status=Pending%20Review")).json();
  win.refreshEscalationBadge();
  await waitFor(() => doc.getElementById("escalation-count-badge").textContent === String(escalations.length));
  win.switchTab("knowledge");
  await waitFor(() => !doc.getElementById("kb-files-list").textContent.includes("Loading KB files"));
  win.switchTab("settings");
  await waitFor(() => !!doc.getElementById("cfg-gemini-model").value);
  document.body.dataset.result = "pass";
}
window.addEventListener("load", () => check().catch(err => {
  document.body.dataset.result = "fail";
  document.body.append(err.message);
}));
</script></body></html>"""

COMPLAINT_HARNESS = """<!doctype html><html><body data-result="pending">
<iframe id="app" src="/"></iframe>
<script>
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function check() {
  const win = document.getElementById("app").contentWindow;
  const doc = win.document;
  for (let i = 0; i < 100 && typeof win.handleChatSubmit !== "function"; i++) await sleep(100);
  if (typeof win.handleChatSubmit !== "function") throw new Error("Dashboard did not load");
  const fetchOriginal = win.fetch.bind(win);
  let submission;
  win.fetch = (url, options) => {
    if (url === "/api/chat") submission = JSON.parse(options.body);
    return fetchOriginal(url, options);
  };
  win.switchTab("chat");
  doc.getElementById("user-name").value = "Synthetic Browser";
  doc.getElementById("user-email").value = "browser@example.invalid";
  win.setSamplePrompt("complaint");
  await win.handleChatSubmit({preventDefault() {}});
  const id = doc.getElementById("trace-enquiry-id").textContent;
  if (!id.startsWith("ENQ-") || doc.getElementById("chat-send-btn").disabled ||
      !doc.getElementById("chat-messages").textContent.includes("human review queue"))
    throw new Error("Complaint response failed");
  const replay = await fetchOriginal("/api/chat", {method: "POST",
    headers: {"Content-Type": "application/json"}, body: JSON.stringify(submission)});
  if (!replay.ok || (await replay.json()).enquiry_id !== id) throw new Error("Replay failed");
  const trace = await (await fetchOriginal("/api/enquiries/" + id + "/traces")).json();
  const queue = await (await fetchOriginal("/api/escalations")).json();
  if (!trace.agent_steps.length || queue.filter(row => row.enquiry_id === id).length !== 1)
    throw new Error("Trace or escalation missing");
  win.switchTab("enquiries");
  for (let i = 0; i < 100 && !doc.getElementById("enquiries-tbody").textContent.includes(id); i++) await sleep(100);
  if (!doc.getElementById("enquiries-tbody").textContent.includes(id)) throw new Error("Stored ticket missing");
  document.body.dataset.result = "pass";
}
window.addEventListener("load", () => check().catch(err => {
  document.body.dataset.result = "fail";
  document.body.append(err.message);
}));
</script></body></html>"""


def serve(port):
    # Prevent the project dotenv loader from overriding the isolated environment.
    import dotenv

    dotenv.load_dotenv = lambda *args, **kwargs: False
    sys.path.insert(0, str(ROOT))
    from app.database import db_manager
    from app.main import app
    from fastapi.responses import HTMLResponse
    import uvicorn

    if os.environ.get("AMI_BROWSER_COMPLAINT") == "1":
        from types import SimpleNamespace
        from app.services.llm_client import llm_client

        def generate_content(**kwargs):
            call = SimpleNamespace(id="lookup-1", name="lookup_customer_history", args={})
            part = SimpleNamespace(function_call=call)
            return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))])

        llm_client.get_genai_client = lambda: SimpleNamespace(
            models=SimpleNamespace(generate_content=generate_content))

    if os.environ.get("AMI_BROWSER_FALLBACK") == "1":
        from types import SimpleNamespace
        from app.services.llm_client import llm_client

        def unavailable(**kwargs):
            raise TimeoutError("Synthetic browser timeout")

        llm_client.get_genai_client = lambda: SimpleNamespace(
            models=SimpleNamespace(generate_content=unavailable))

    for ticket, category in [("ENQ-20261224-692D04", "Billing"), ("ENQ-OTHER", "Sales")]:
        db_manager.upsert_enquiry(
            enquiry_id=ticket, session_id=ticket, user_name="Test Customer",
            user_email="test@example.com", raw_message="Sample enquiry",
            category=category, secondary_category=None, priority="Normal",
            sentiment="Neutral", confidence=0.9, reasoning="Test", subject="Test",
        )

    @app.get("/browser-smoke", response_class=HTMLResponse)
    def browser_smoke():
        return COMPLAINT_HARNESS if os.environ.get("AMI_BROWSER_COMPLAINT") == "1" else HARNESS

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="error")


def main():
    candidates = [
        os.environ.get("CHROME_PATH"),
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    browser = next((p for p in candidates if p and Path(p).is_file()), None)
    if not browser:
        raise SystemExit("Chrome or Edge not found. Set CHROME_PATH to its executable.")
    with tempfile.TemporaryDirectory(prefix="ami-browser-") as tmp:
        if "--snapshot" in sys.argv:
            original = (ROOT / "data/storage/ami_ors.db").resolve()
            source = sqlite3.connect(original.as_uri() + "?mode=ro&immutable=1", uri=True)
            target = sqlite3.connect(str(Path(tmp) / "test.db"))
            try:
                source.backup(target)
            finally:
                target.close()
                source.close()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = os.environ.copy()
        env.update({
            "SQLITE_DB_PATH": str(Path(tmp) / "test.db"), "OFFLINE_MOCK_MODE": "True",
            "AMI_SQLITE_OVERRIDE": str(Path(tmp) / "test.db"),
            "EMAIL_MODE": "mock", "PINECONE_API_KEY": "", "GEMINI_API_KEY": "",
            "GOOGLE_SHEET_ID": "", "GOOGLE_DRIVE_FOLDER_ID": "",
        })
        if "--complaint" in sys.argv:
            env.update({"AMI_BROWSER_COMPLAINT": "1", "OFFLINE_MOCK_MODE": "False",
                        "LLM_PROVIDER": "gemini", "GEMINI_API_KEY": "test-placeholder",
                        "MAX_AGENT_STEPS": "3"})
        if "--fallback" in sys.argv:
            env.update({"AMI_BROWSER_FALLBACK": "1", "OFFLINE_MOCK_MODE": "False",
                        "LLM_PROVIDER": "gemini", "GEMINI_API_KEY": "test-placeholder"})
        server = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--serve", str(port)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            url = f"http://127.0.0.1:{port}/browser-smoke" + ("?fallback=1" if "--fallback" in sys.argv else "")
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("Smoke test server exited early")
                try:
                    with urllib.request.urlopen(url, timeout=1):
                        break
                except (OSError, urllib.error.URLError):
                    time.sleep(0.2)
            else:
                raise RuntimeError("Smoke test server did not start")
            result = subprocess.run(
                [browser, "--headless", "--disable-gpu", "--disable-breakpad", "--disable-crash-reporter",
                 "--no-first-run", f"--user-data-dir={tmp}/profile",
                 "--dump-dom", "--virtual-time-budget=20000", url],
                capture_output=True, text=True, timeout=60,
            )
            if 'data-result="pass"' not in result.stdout:
                state = re.search(r'<body data-result="(\w+)">', result.stdout)
                detail = re.search(r'</script>([^<]+)</body>', result.stdout)
                if result.returncode:
                    print("Browser startup diagnostic:", result.stderr[-800:], file=sys.stderr)
                raise RuntimeError(
                    f"Browser smoke test failed (exit {result.returncode}, "
                    f"state {state.group(1) if state else 'unavailable'}, "
                    f"detail {detail.group(1) if detail else 'unavailable'})"
                )
            def read_ids(route, key):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{route}", timeout=5) as response:
                    return {row[key] for row in json.load(response)}

            before = (read_ids("/api/enquiries?limit=500", "enquiry_id"),
                      read_ids("/api/escalations", "enquiry_id"))
            server.terminate()
            server.wait(timeout=10)
            server = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--serve", str(port)],
                cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("Restarted smoke server exited early")
                try:
                    after = (read_ids("/api/enquiries?limit=500", "enquiry_id"),
                             read_ids("/api/escalations", "enquiry_id"))
                    break
                except (OSError, urllib.error.URLError):
                    time.sleep(0.2)
            else:
                raise RuntimeError("Restarted smoke server did not start")
            if before != after:
                raise RuntimeError("Records changed across restart")
            print("Browser dashboard smoke test passed" + (" (read-only original snapshot)" if "--snapshot" in sys.argv else ""))
            print(f"Restart persistence passed: {len(after[0])} enquiries, {len(after[1])} escalations")
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--serve":
        serve(int(sys.argv[2]))
    else:
        main()
