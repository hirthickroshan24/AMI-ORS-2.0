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
  GEMINI_MODEL=gemini-2.5-flash
  OFFLINE_MOCK_MODE=False
  EMAIL_MODE=mock
  ```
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
