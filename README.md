# Telegram AI Chat Mini App (Gemma 4)

A complete, locally runnable, mobile-first Telegram Mini App inspired by ChatGPT, powered by **Gemma 4** via the official **Google Gemini API (`google-genai`)**, **FastAPI**, **MySQL**, and **React + TypeScript**.

> **No Docker required.** The entire stack runs directly on your machine using Python, Node.js, and a locally installed MySQL Server.

---

## Architecture Overview

```
Telegram Client (Mobile / Desktop)
   │  Opens WebApp over temporary HTTPS tunnel (cloudflared / ngrok)
   ▼
Frontend (React + TypeScript + Vite + Tailwind CSS)
   │  Sends Telegram initData once -> receives HS256 session JWT
   │  Proxies /api/* to FastAPI on 127.0.0.1:8000 during local dev
   ▼
Backend (FastAPI + SQLAlchemy 2.0 + Alembic)
   ├── core/security.py         -> Verifies Telegram initData HMAC-SHA256 & HS256 JWTs
   ├── services/chat_service.py -> Enforces ownership, concurrency lock (HTTP 409), thinking-level rules
   ├── services/generation_manager.py -> Runs Gemma 4 calls in decoupled asyncio tasks
   ├── ai/gemma_service.py      -> Calls google-genai generate_content with ThinkingConfig
   └── repositories/*           -> Persists Users, Conversations, Messages in MySQL
   │
   ▼
Local MySQL Server (utf8mb4)   &   Google Gemini API (gemma-4-26b-a4b-it)
```

### How Key Flows Work
1. **Authentication:** The Mini App reads `window.Telegram.WebApp.initData` and posts it to `POST /api/auth/telegram`. The backend verifies the HMAC-SHA256 signature using `TELEGRAM_BOT_TOKEN`, checks `auth_date` freshness, upserts the Telegram user in MySQL, and returns a signed HS256 Bearer token. All subsequent API calls authenticate with that token and scope every query by `user_id`.
2. **Non-blocking Generation & Switching Conversations:** Submitting a message saves the user message and a `processing` assistant placeholder in MySQL, then schedules an independent background `asyncio.Task` and immediately returns `HTTP 202`. The frontend polls `GET /api/conversations/{id}/messages/{msg_id}/status` for every active conversation independently, so switching chats or starting a New Chat never cancels an in-flight reply.
3. **Concurrency, Retries & Restart Recovery:** Database row locking (`SELECT ... FOR UPDATE`) prevents duplicate simultaneous generations in the same conversation (`HTTP 409`), while allowing parallel generations in different conversations. Failed responses stay attached to the original user message (`reply_to_message_id`) and can be retried via `POST .../retry` without duplicating the user message. On backend startup (and after stale timeouts), interrupted `processing` rows are automatically marked `failed` so users can retry them.

---

## Technologies Used

- **Frontend:** React 18, TypeScript, Vite, Tailwind CSS, Telegram WebApp JS SDK, `react-markdown`, `remark-gfm`, `rehype-sanitize`, `react-syntax-highlighter`, `lucide-react`, Vitest + React Testing Library.
- **Backend:** Python 3.10+, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, PyMySQL, `google-genai`, Pytest.
- **Database:** Local MySQL Server (`utf8mb4`).
- **Bot Launcher:** Lightweight Python script (`bot/run_bot.py`) using `httpx`.

---

## Project Folder Structure

```
telegram-ai-chat-miniapp/
├── README.md
├── .gitignore
├── bot/
│   ├── requirements.txt
│   └── run_bot.py                      # Sets WebApp menu button & handles /start
├── backend/
│   ├── .env.example
│   ├── requirements.txt
│   ├── alembic.ini
│   ├── pytest.ini
│   ├── alembic/
│   │   ├── env.py
│   │   └── versions/
│   │       └── 20261224_0001_initial_schema.py
│   ├── app/
│   │   ├── main.py                     # FastAPI app factory, CORS, startup recovery
│   │   ├── core/                       # Config, Telegram HMAC + JWT security, rate limiter
│   │   ├── database/                   # SQLAlchemy engine & session factory
│   │   ├── models/                     # User, Conversation, Message ORM models
│   │   ├── schemas/                    # Pydantic request/response models
│   │   ├── repositories/               # Data access layer scoped by user ownership
│   │   ├── ai/                         # Gemma 4 google-genai wrapper & error mapping
│   │   ├── services/                   # Title generator, context window, GenerationManager, ChatService
│   │   └── api/                        # Dependencies & REST routes (/auth, /conversations, /messages)
│   └── tests/                          # Unit & integration test suite (pytest)
└── frontend/
    ├── .env.example
    ├── package.json
    ├── vite.config.ts                  # Proxies /api -> http://127.0.0.1:8000
    ├── vitest.config.ts
    ├── index.html                      # Loads https://telegram.org/js/telegram-web-app.js
    └── src/
        ├── App.tsx
        ├── types/api.ts
        ├── utils/telegram.ts
        ├── services/apiClient.ts
        ├── hooks/useChatApp.ts
        ├── features/
        │   ├── auth/                   # AuthContext, TelegramOnlyScreen, AuthErrorScreen
        │   ├── settings/               # ThemeContext, ThemeToggle, ThinkingLevelSelector
        │   ├── conversations/          # Responsive Sidebar
        │   └── chat/                   # ChatView, WelcomeState, MessageList, MessageBubble, MarkdownRenderer, MessageInput
        └── test/
            └── App.test.tsx
```

---

## Local Setup Instructions (No Docker)

### Prerequisites
- **Python 3.10+**
- **Node.js 20+** and **npm**
- **MySQL Server 8.0+** installed and running locally
- A **Telegram Bot Token** from `@BotFather`
- A **Google AI Studio API Key** from https://aistudio.google.com/apikey
- A temporary HTTPS tunnel tool for testing inside Telegram (`cloudflared` or `ngrok`)

---

### Step 1: Create the Local MySQL Database

Log into your local MySQL server and create a `utf8mb4` database (required for emojis and Persian/non-Latin scripts):

```sql
CREATE DATABASE telegram_ai_chat
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;
```

*(Optional)* Create a dedicated MySQL user:

```sql
CREATE USER 'tgchat'@'localhost' IDENTIFIED BY 'strong_local_password';
GRANT ALL PRIVILEGES ON telegram_ai_chat.* TO 'tgchat'@'localhost';
FLUSH PRIVILEGES;
```

---

### Step 2: Configure Environment Variables

1. Copy `backend/.env.example` to `backend/.env`:
   ```bash
   cd backend
   cp .env.example .env
   ```
2. Edit `backend/.env` and fill in:
   - `SECRET_KEY`: generate a secure random string (e.g. `python -c "import secrets; print(secrets.token_urlsafe(48))"`).
   - `TELEGRAM_BOT_TOKEN`: token from `@BotFather`.
   - `TELEGRAM_BOT_USERNAME`: your bot's username without `@`.
   - `TELEGRAM_WEBAPP_URL`: temporary HTTPS tunnel URL from Step 6 (update once your tunnel is running).
   - `GOOGLE_API_KEY`: API key from Google AI Studio.
   - `GEMMA_MODEL`: leave as `gemma-4-26b-a4b-it` (alternative supported model: `gemma-4-31b-it`).
   - `DATABASE_URL`: `mysql+pymysql://<user>:<password>@127.0.0.1:3306/telegram_ai_chat?charset=utf8mb4`.
   - `TELEGRAM_INITDATA_MAX_AGE`: default `3600` (1 hour).

3. Copy `frontend/.env.example` to `frontend/.env`:
   ```bash
   cd ../frontend
   cp .env.example .env
   ```
   Leave `VITE_API_BASE_URL` blank for local development so Vite proxies `/api` directly to `http://127.0.0.1:8000` (avoiding CORS and mixed-content issues over the HTTPS tunnel). Optionally set `VITE_TELEGRAM_BOT_USERNAME`.

---

### Step 3: Install Backend Dependencies & Run Migrations

```bash
cd backend
python -m venv .venv

# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# macOS / Linux:
source .venv/bin/activate

pip install -r requirements.txt
alembic upgrade head
```

---

### Step 4: Start the FastAPI Backend

From `backend/` (with virtual environment active):

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Verify it is running by visiting `http://127.0.0.1:8000/api/health` (expected: `{"status":"ok"}`).

---

### Step 5: Install Frontend Dependencies & Start Vite

In a second terminal:

```bash
cd frontend
npm install
npm run dev
```

The frontend runs at `http://localhost:5173` and automatically proxies `/api/*` requests to `http://127.0.0.1:8000`.

---

### Step 6: Expose Local Frontend via Temporary HTTPS Tunnel

Telegram requires Mini Apps to be served over **HTTPS**. Because Vite proxies `/api` to FastAPI, you only need **one** tunnel pointing to port `5173`.

**Option A — Cloudflare Tunnel (free, no account required):**
```bash
cloudflared tunnel --url http://localhost:5173
```
Copy the generated `https://xxxx.trycloudflare.com` URL.

**Option B — ngrok:**
```bash
ngrok http 5173
```
Copy the generated `https://xxxx.ngrok-free.app` URL.

Put that HTTPS URL into `backend/.env` as `TELEGRAM_WEBAPP_URL`, then restart the FastAPI backend so CORS automatically allows that origin.

---

### Step 7: Configure and Run the Telegram Bot

1. Create a bot in Telegram via `@BotFather` (`/newbot`) and copy the token into `backend/.env` (`TELEGRAM_BOT_TOKEN`).
2. In a third terminal, run the launcher bot (it automatically calls `setChatMenuButton` with `TELEGRAM_WEBAPP_URL` and responds to `/start` with an **Open AI Chat** Web App button):
   ```bash
   cd bot
   pip install -r requirements.txt
   python run_bot.py
   ```
3. Open your bot in Telegram, send `/start`, and tap **Open AI Chat** (or tap the Menu button next to the message bar).

---

## Gemma 4 & Thinking Level Configuration

- Configured via `GEMMA_MODEL` in `backend/.env`.
- Default model: `gemma-4-26b-a4b-it`.
- Alternative documented model: `gemma-4-31b-it`.
- The backend **never** silently switches models if the configured model fails.
- Thinking levels use `google-genai`'s `types.ThinkingConfig(thinking_level=...)`:
  - **Normal** -> `MINIMAL`
  - **High** -> `HIGH`
- **Quick Live API Verification (once your `GOOGLE_API_KEY` is configured):**
  ```bash
  cd backend
  python -c "import asyncio; from app.core.config import get_settings; from app.ai.gemma_service import GemmaAIService, ChatTurn; s=get_settings(); svc=GemmaAIService(s.GOOGLE_API_KEY, s.GEMMA_MODEL); print(asyncio.run(svc.generate_reply([ChatTurn('user', 'Say hello in one sentence.')], 'normal')))"
  ```

---

## Running Automated Tests

### Backend Tests (Pytest)
Uses an isolated in-memory SQLite database and a mocked AI service (zero paid/live API calls):
```bash
cd backend
pytest -v
```

### Frontend Tests (Vitest + React Testing Library)
```bash
cd frontend
npm test
```

---

## Common Errors & Troubleshooting

| Problem | Cause & Fix |
|---|---|
| Screen says **"Open Inside Telegram"** | You opened `localhost:5173` or the tunnel URL in a regular browser. Launch it via your Telegram bot's `/start` button or Menu button. |
| **401 Authentication Failed** | Verify `TELEGRAM_BOT_TOKEN` in `backend/.env` matches the exact bot launching the Mini App, and ensure system clocks are synced (otherwise `auth_date` may fail `TELEGRAM_INITDATA_MAX_AGE`). |
| **MySQL connection refused / Access denied** | Ensure your local MySQL Server service is running, the `telegram_ai_chat` database exists, and `DATABASE_URL` credentials are correct. |
| **AI service authentication failed / Model unavailable** | Check `GOOGLE_API_KEY` from Google AI Studio and verify `GEMMA_MODEL` (`gemma-4-26b-a4b-it` or `gemma-4-31b-it`) is accessible on your API key/region. |
| **Tunnel URL blocked by Vite** | `vite.config.ts` sets `allowedHosts: true` for Vite 6 tunnel compatibility. Ensure Vite is running on port `5173`. |
| **Restarted backend while a reply was generating** | Startup recovery marks interrupted messages as `failed`. Reopen the chat and tap **Retry**. |
