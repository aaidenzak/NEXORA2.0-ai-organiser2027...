# VELORA — Personal Intelligence System (AI Organiser)

VELORA is a local-first AI personal organiser built with **FastAPI**, **SQLite**, and vanilla **HTML/CSS/JavaScript**. Paste messy meeting notes, voice-note transcripts, or study/project brain dumps and VELORA turns them into a concise summary, key points, and structured action items (with owner and due date where stated), then keeps everything organised in one workspace with task filters, project grouping, commitment tracking, a daily focus planner, and Q&A over your past notes.

---

## 1. How to run it

### Option A: Windows one-click start
1. Install **Python 3.10 or newer** from https://www.python.org/downloads/windows/ (tick **Add Python to PATH**).
2. Open the `Nexora_AI_Organiser` folder and double-click `run_windows.bat`.
3. On first run it creates `.venv`, installs `requirements.txt`, and starts the server at **http://127.0.0.1:8000**.
4. Create an account in the browser and use the **Load sample** buttons in **Knowledge & notes** to test the three included sample notes (`sample_notes/business_planning.txt`, `sample_notes/project_meeting.txt`, `sample_notes/study_planning.txt`).

### Option B: Mac / Linux
```bash
cd Nexora_AI_Organiser
chmod +x run_mac_linux.sh
./run_mac_linux.sh
```
Then open **http://127.0.0.1:8000**.

### Option C: Manual CLI
```bash
cd Nexora_AI_Organiser
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --host 127.0.0.1 --port 8000
```

### Optional Gemini AI key (free tier supported)
VELORA works out of the box with no API key using deterministic local summarisation and heuristic action-item extraction. To enable **Gemini** (`gemini-2.0-flash` by default):
1. Copy `.env.example` to `.env`.
2. Set `GEMINI_API_KEY=your_key_here` (get a free key at https://aistudio.google.com/).
3. Restart the server. `.env` is listed in `.gitignore` so secrets stay out of version control.

### Run automated tests
```bash
python -m unittest discover -s tests -v
```

---

## 2. Decisions I made and why

- **FastAPI + SQLite + Vanilla JS (zero build step):** Keeps the app fast, self-contained, and easy for anyone to run locally without Node/npm toolchain issues or external databases.
- **Dual-mode intelligence (Gemini + deterministic offline fallback):** Calling an LLM with strict JSON output (`responseMimeType: "application/json"`, `temperature: 0.2`) gives high-quality summaries and extraction on messy text, while the rule-based fallback (`extract()` in `app.py`) guarantees the app still runs reliably when offline, rate-limited, or tested without an API key.
- **Honest handling of missing owners and dates (`Confirmed` vs `Inferred`):** Instead of inventing an owner or guessing a calendar date when a note says *"Prepare a simple monthly expenses report. No owner was assigned."*, VELORA leaves `owner` / `due_date` blank and flags the task as `Inferred` (`Needs review` in the UI). Users can filter **My tasks** by `Needs owner/date` to clarify them.
- **Organising beyond a flat to-do list:** In addition to a central task list with status/priority filters, VELORA groups tasks into **Projects**, tracks interpersonal promises in **Commitments**, generates **Daily Planner** focus blocks from workday preferences, and lets you **Ask your past notes** (`POST /api/notes/ask`) to retrieve answers from saved notes and tasks.
- **Human-in-the-loop safety:** AI suggestions (planning steps, extracted tasks, daily schedule) are persisted locally or shown for review; VELORA never sends emails, messages, or external API mutations autonomously.

---

## 3. How I used AI to build it

- **Architecture & scaffolding:** Used AI coding tools to draft the initial FastAPI endpoints, SQLite schema, and single-page vanilla JS dashboard layout.
- **Prompt & extraction iteration:** Iterated on the Gemini JSON extraction prompt and the offline regex patterns (`_ACTION_RE`, `_DUE_RE`, `_OWNER_RE`, `_NON_ACTION_RE`) against the three sample note sets.
- **Testing & verification:** Used AI to help write unit and integration tests (`tests/test_logic.py`), then ran every test locally and inspected the extracted outputs line by line.

---

## 4. One place the AI got it wrong and what I did about it

1. **Missed natural dates & tentative sentences in offline extraction:** The initial AI-generated regex for `extract()` only matched `YYYY-MM-DD` and simple weekday names, so it missed `"by 20 December"`, `"next Wednesday"`, `"before the end of the week"`, and `"this evening"` in the sample notes. It also risked treating `"No owner was assigned"` or tentative ideas (`"Maybe introduce..."`) inconsistently, and didn't load `.env` inside `app.py` when launched directly with `uvicorn`.
2. **Silent UI re-render bug:** In `static/app.js`, submitting a note rendered the AI summary into `#noteResult` and then immediately called `notesPage(c)` on the next statement, which wiped `#noteResult` before the user could read the summary or extracted tasks.

**What I did about it:**
- Replaced the naive regexes with explicit, tested patterns for natural/relative dates and non-actionable phrasing, added `.env` loading in `app.py`, and wrote unit tests in `tests/test_logic.py` covering all three files in `sample_notes/`.
- Fixed `notesPage(c, lastResult)` so the summary, key points, and extracted action items remain visible after saving, and added one-click sample loaders and an inline note viewer.

---

## 5. What I would improve with more time

- **Natural-language date resolution:** Convert relative phrases like `"next Wednesday"` or `"before the end of the week"` into concrete `YYYY-MM-DD` dates using the note's creation timestamp, while preserving the original phrase.
- **Semantic search / embeddings for past notes:** Upgrade `POST /api/notes/ask` from keyword scoring to local embeddings so it finds relevant notes even when different words are used.
- **Voice & file upload:** Support direct audio transcription and PDF/DOCX text extraction in the browser instead of copy-pasting text.
- **Production auth & deployment:** Add proper session expiry, password reset, and HTTPS deployment (currently designed as a local single-computer MVP).
- **Automated browser/UI tests:** Add Playwright tests to complement the Python unit and FastAPI `TestClient` suite.
