"""Optional real-browser smoke test. Run with the project virtual environment."""

import os
import re
import shutil
import socket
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

    for ticket, category in [("ENQ-20261224-692D04", "Billing"), ("ENQ-OTHER", "Sales")]:
        db_manager.upsert_enquiry(
            enquiry_id=ticket, session_id=ticket, user_name="Test Customer",
            user_email="test@example.com", raw_message="Sample enquiry",
            category=category, secondary_category=None, priority="Normal",
            sentiment="Neutral", confidence=0.9, reasoning="Test", subject="Test",
        )

    @app.get("/browser-smoke", response_class=HTMLResponse)
    def browser_smoke():
        return HARNESS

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
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = os.environ.copy()
        env.update({
            "SQLITE_DB_PATH": str(Path(tmp) / "test.db"), "OFFLINE_MOCK_MODE": "True",
            "EMAIL_MODE": "mock", "PINECONE_API_KEY": "", "GEMINI_API_KEY": "",
            "GOOGLE_SHEET_ID": "", "GOOGLE_DRIVE_FOLDER_ID": "",
        })
        server = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--serve", str(port)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            url = f"http://127.0.0.1:{port}/browser-smoke"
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
                [browser, "--headless", "--disable-gpu", f"--user-data-dir={tmp}/profile",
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
            print("Browser search smoke test passed")
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--serve":
        serve(int(sys.argv[2]))
    else:
        main()
