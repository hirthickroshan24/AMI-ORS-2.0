# GitHub Submission & Security Checklist

Complete every item below before pushing your upgraded **AMI-ORS 2.0** repository to GitHub.

---

## 1. Security & Secrets Verification
- [x] `.gitignore` exists and ignores `.env`, `credentials.json`, `.venv/`, `__pycache__/`, `*.pyc`, and `data/storage/*.db`.
- [x] `.env`, `__pycache__/*.pyc`, and `data/storage/enquiries.json` have been removed from Git tracking (`git rm --cached`).
- [ ] **Manual User Action Required:** Rotate/revoke the old `GEMINI_API_KEY`, `PINECONE_API_KEY`, and `SMTP_PASSWORD` that were exposed in the original commit `4e097c88` (Google has already flagged the old Gemini key as leaked).
- [ ] *(Optional if making repository public)* Clean the old commit history of `.env` using `git filter-repo` if required by your institution, or keep the repository Private if preserving original commit `4e097c88` verbatim.

## 2. Code & Functional Verification
- [x] Virtual environment `.venv` created and `requirements.txt` installs cleanly.
- [x] Modern `google-genai` SDK integrated (`app/services/llm_client.py`, `app/agent/support_agent.py`).
- [x] SQLite database (`app/database.py`) stores enquiries, conversation history, agent traces, escalations, and mock email logs.
- [x] PDF & Knowledge Base ingestion handles `Customer_Inquiry_Policy_v1.0.pdf` and `.pdf`/`.txt` uploads safely.
- [x] `pytest -v` passes all automated tests with isolated fixtures.
- [ ] Live browser smoke test verified on `http://127.0.0.1:8000`.

## 3. Capstone Documentation
- [x] `README.md` with original team credits & quick start
- [x] `docs/PROJECT_ANALYSIS.md`
- [x] `docs/IMPLEMENTATION_PLAN.md`
- [x] `docs/DEVELOPMENT_LOG.md`
- [x] `docs/ARCHITECTURE_AND_WORKFLOW.md`
- [x] `docs/API_DOCUMENTATION.md`
- [x] `docs/CAPSTONE_REPORT.md`
- [x] `docs/SETUP_AND_EXECUTION_GUIDE.md`
- [x] `docs/DEMONSTRATION_GUIDE.md`
- [x] `docs/BEGINNER_GUIDE.md`
- [x] `docs/WIPRO_INTERVIEW_GUIDE.md`

## 4. Final Git Push (Run ONLY After User Approval)
```powershell
git status
git push origin main
```
