# Setup & Execution Guide — AMI-ORS 2.0

## Prerequisites
- **Python 3.10+** installed
- **Git** installed
- *(Optional)* A **Google Gemini API Key** from Google AI Studio (`https://aistudio.google.com/`)
- *(Optional)* Pinecone API key & Google Service Account JSON for cloud integrations

---

## Step 1: Open the Project Folder
```powershell
cd E:\Wipro\AMI-ORS-2.0
```

## Step 2: Create and Activate Virtual Environment
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

## Step 3: Install Required Dependencies
```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Step 4: Configure Environment Variables (`.env`)
Copy the template if `.env` does not exist:
```powershell
Copy-Item .env.example .env
```
Open `.env` in your editor and configure:
- **For Live Gemini AI Agent:**
  ```env
  LLM_PROVIDER=gemini
  GEMINI_API_KEY=your_fresh_gemini_api_key_here
  GEMINI_MODEL=gemini-3.8-flash
  OFFLINE_MOCK_MODE=False
  EMAIL_MODE=mock
  ```
- **For Live OpenAI AI Agent (alternative to Gemini; optional):**
  ```env
  LLM_PROVIDER=openai
  OPENAI_API_KEY=your_fresh_openai_api_key_here
  OPENAI_MODEL=gpt-6.1-terra
  OFFLINE_MOCK_MODE=False
  EMAIL_MODE=mock
  ```
  Both providers can also be configured and switched from the dashboard's Settings tab without
  editing `.env` directly. Knowledge-base search and embeddings always use Gemini, so a
  `GEMINI_API_KEY` is still required for retrieval even when `LLM_PROVIDER=openai`.
- **For Offline Demo / Evaluation without Internet or API Key:**
  ```env
  OFFLINE_MOCK_MODE=True
  EMAIL_MODE=mock
  ```

> **Important Security Note:** Keep `EMAIL_MODE=mock` during demos so no external emails are sent accidentally. Never commit `.env` to GitHub.

## Step 5: Run the Application
```powershell
python run.py
```
Open **http://127.0.0.1:8000** in your browser.

## Step 6: Run Automated Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## Optional: Automatic provider fallback (Phase 3)

- Setting: `AI_FALLBACK_ENABLED` (default `False`). Turn it on in Settings under the provider card, or set it in `.env`.
- Fallback goes Gemini to OpenAI, or OpenAI to Gemini, only when the primary fails with a timeout, rate limit, outage or connection error.
- Fallback never runs for auth or invalid-request errors, and never after a ticket has been saved.
- The chat response shows `provider_used`, `primary_provider`, `fallback_used` and `fallback_reason`.
- The secondary provider must have its own credentials (`GEMINI_API_KEY` or `OPENAI_API_KEY`); otherwise no fallback happens.
