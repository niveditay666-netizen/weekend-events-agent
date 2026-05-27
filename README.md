# Weekend Events Agent

An autonomous AI concierge that discovers real Pittsburgh events every weekend and delivers a curated, styled digest to your inbox — no manual searching required.

Built as a portfolio demonstration of production-grade agentic systems: real-time web grounding, multi-tier resilience, structured email delivery, and scheduled autonomous execution.

---

## What It Does

Every Thursday at 10 AM, the agent:

- Searches the live web for Pittsburgh events across 4 curated categories
- Fetches live weekend weather from a free API
- Formats everything into a styled HTML email with per-event source links
- Delivers it directly to your inbox via Gmail SMTP

**Example output (Live Music section):**
```
Ryan Bingham & The Texas Gentlemen — Fri, May 22, 8:00 PM — Stage AE, North Shore
World Goth Day Party 2026 — Fri, May 22, 8:30 PM — Mr. Smalls, Millvale
Jazz at Con Alma — Fri, May 22, 7:00 PM — Con Alma, Downtown
```

---

## Stack

| Layer | Technology |
|---|---|
| LLM | Gemini 2.5 Flash (primary) · 2.5 Flash Lite · 2.5 Pro (fallbacks) |
| Web Grounding | Google Search via Gemini native grounding API |
| Weather | Open-Meteo (free, no API key) |
| Email Delivery | Gmail SMTP · MIMEMultipart HTML + plain-text |
| Scheduling | Claude Code scheduled tasks |
| Runtime | Python 3 · zero non-standard dependencies except `google-genai` and `markdown` |

---

## How It Works

```
Thursday 10 AM
      │
      ▼
┌─────────────────────┐
│  Compute weekend    │  Friday–Sunday window with Thursday-night clamping
│  date window        │  (4 - weekday) % 7 modulo logic
└────────┬────────────┘
         │
         ▼
┌─────────────────────┐
│  Fetch weather      │  Open-Meteo API → WMO code → human-readable summary
│  (Open-Meteo)       │  Fri/Sat/Sun temps + rain probability
└────────┬────────────┘
         │
         ▼
┌─────────────────────┐
│  Gemini Call 1      │  Google Search grounding enabled
│  Event Discovery    │  Searches live web for real events this weekend
│                     │  Priority ladder: Metal→Jazz→Rock (Music)
│                     │                  Salsa/Bachata→Ballet (Dance)
│                     │                  Pop-ups→Markets (Culinary)
│                     │                  Gallery crawls→Exhibitions (Arts)
└────────┬────────────┘
         │  Returns: event text + grounding metadata (source URLs)
         ▼
┌─────────────────────┐
│  Gemini Call 2      │  No grounding — pure formatting
│  Source Injection   │  Maps each event bullet → most relevant source URL
│                     │  Injects [Source](URL) inline per event
└────────┬────────────┘
         │
         ▼
┌─────────────────────┐
│  Assemble + Send    │  Weather prepended · Markdown → HTML
│                     │  MIMEMultipart email → Gmail SMTP
└─────────────────────┘
```

**Why two Gemini calls?**
Google Search grounding places source citations in response metadata, not inline in generated text — this is a platform behavior that prompt engineering cannot override. The second call (cheap, no grounding) takes the event list and source URLs and matches them together, producing per-event clickable links.

---

## Resilience Design

The agent is built to never silently fail:

- **Model fallback chain** — `gemini-2.5-flash` → `gemini-2.5-flash-lite` → `gemini-2.5-pro`. Each tier is tried before giving up
- **Smart retry logic** — detects 503 (overloaded, wait and retry) vs 429 (quota exhausted, skip to next tier) vs 404 (wrong model name, skip immediately)
- **Email fallback** — if SMTP delivery fails, the full digest is printed to console so content is never lost
- **Weather isolation** — weather fetch failure never blocks event discovery; it's prepended only if successful

---

## Event Categories & Priority

Events are selected using a preference-weighted priority ladder per category:

| Category | Preferred | Fallback |
|---|---|---|
| Live Music | Heavy Metal · Hardcore | Jazz → Rock → any live performance |
| Dance | Latin socials (Salsa · Bachata) | Contemporary · Ballet performances |
| Culinary | Pop-ups · Night markets · Food truck festivals | Any dining event |
| Visual Arts | Gallery crawls · Museum nights | Any exhibition |

The dance search query is preference-encoded at retrieval time (`"Pittsburgh salsa bachata dance social"`), so Google returns targeted results before the model even applies the priority ladder.

---

## Setup

**Requirements:**
- Python 3.9+
- Gemini API key (free tier at [aistudio.google.com](https://aistudio.google.com))
- Gmail account with App Password enabled (requires 2-Step Verification)

**Install dependencies:**
```bash
pip install google-genai markdown
```

**Configure `.env`:**
```
GEMINI_API_KEY=your_gemini_api_key
EMAIL_SENDER=your_gmail@gmail.com
EMAIL_PASSWORD=your_16_char_app_password
EMAIL_RECEIVER=recipient@gmail.com
```

**Run manually:**
```bash
python3 main.py
```

---

## Project Structure

```
Weekend Events/
├── main.py              # Full agent pipeline (single file)
│   ├── _load_dotenv()           # Zero-dependency .env loader
│   ├── fetch_weather_summary()  # Open-Meteo integration
│   ├── build_system_instruction() # Prompt with priority ladders
│   ├── generate_digest()        # Gemini call 1 — grounded event search
│   ├── _embed_inline_sources()  # Gemini call 2 — source link injection
│   ├── assemble_digest_body()   # Markdown assembly
│   ├── _wrap_in_html_shell()    # HTML email template
│   └── send_digest_email()      # SMTP delivery with fallback
├── .env                 # Secrets (gitignored)
├── .env.example         # Template for setup
└── .gitignore
```

---

## Key Design Decisions

**Single file, minimal dependencies** — the entire pipeline lives in `main.py` with no framework overhead. Only two pip packages: `google-genai` (SDK) and `markdown` (HTML conversion). Everything else uses Python stdlib.

**Real-time grounding over RAG** — events are inherently ephemeral (this Friday's show doesn't exist in any static corpus). Native Google Search grounding was chosen over vector retrieval because the data source is the live web, not a stored knowledge base.

**Two-call architecture** — grounding and formatting are deliberately separated. Merging them into one call produces either no inline links (grounding wins) or fabricated URLs (formatting wins). Separation gives you both.

**`(4 - weekday) % 7` date logic** — a single modulo expression correctly computes days until Friday across all 7 weekdays, including the primary automation case (Thursday night → next day Friday = 1 day ahead).
