"""
Weekend Events Discovery Agent
==============================

An automated, personalized weekend-events concierge for Pittsburgh, PA.

Designed to run unattended (e.g. a Thursday-night cron job), the agent:
  1. Computes the upcoming Friday->Sunday window with absolute calendar dates.
  2. Uses Gemini 2.5 Flash with native Google Search grounding to fetch
     verified, real-world events across four curated categories.
  3. Converts the model's Markdown into a rich, executive-grade HTML digest.
  4. Pushes the digest to the user's inbox over SMTP (with a console fallback).

The script is intentionally resilient: missing email credentials degrade to a
console print, the Gemini call is retried, and grounding metadata is parsed
defensively so a malformed payload never crashes the run.
"""

import os
import sys
import json
import time
import urllib.request
import datetime
from datetime import timedelta
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

import markdown

from google import genai
from google.genai import types


# ---------------------------------------------------------------------------
# Configuration constants
# ---------------------------------------------------------------------------
TARGET_CITY = "Pittsburgh, PA"
MODEL_NAME = "gemini-2.5-flash"
MODEL_FALLBACKS = ["gemini-2.5-flash-lite", "gemini-2.5-pro"]  # tried in order on 5xx
MAX_API_RETRIES = 4
EVENTS_PER_CATEGORY = 3

# Pittsburgh coordinates for the Open-Meteo weather API
PITTSBURGH_LAT = 40.4406
PITTSBURGH_LON = -79.9959

# WMO weather interpretation codes (Open-Meteo standard)
WMO_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Foggy", 48: "Icy fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow",
    80: "Rain showers", 81: "Rain showers", 82: "Heavy showers",
    85: "Snow showers", 86: "Heavy snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail",
}


def _load_dotenv(path=".env"):
    """Load KEY=VALUE pairs from a local .env file into os.environ.

    Keeps secrets (API key, App Password) out of the shell history and the
    codebase. Real environment variables take precedence over .env values.
    Zero-dependency; silently does nothing if the file is absent.
    """
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            # Strip non-breaking spaces / zero-width chars that slip in via copy-paste
            value = value.replace('\xa0', '').replace('​', '').replace('﻿', '')
            os.environ.setdefault(key.strip(), value)


def fetch_weather_summary(friday_str, sunday_str):
    """Fetch a 3-day weekend forecast from Open-Meteo (free, no API key needed).

    Returns a Markdown weather block to prepend to the digest, or an empty
    string on any failure so the rest of the run is never blocked.
    """
    try:
        url = (
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={PITTSBURGH_LAT}&longitude={PITTSBURGH_LON}"
            "&daily=temperature_2m_max,temperature_2m_min"
            ",precipitation_probability_max,weathercode"
            "&temperature_unit=fahrenheit"
            "&timezone=America%2FNew_York"
            f"&start_date={friday_str}&end_date={sunday_str}"
        )
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read())

        daily = data["daily"]
        day_labels = ["Fri", "Sat", "Sun"]
        lines = [f"## Weekend Weather — {TARGET_CITY}\n"]

        for i, date in enumerate(daily["time"]):
            label = day_labels[i] if i < len(day_labels) else date
            high  = int(daily["temperature_2m_max"][i])
            low   = int(daily["temperature_2m_min"][i])
            rain  = daily["precipitation_probability_max"][i] or 0
            code  = daily["weathercode"][i]
            desc  = WMO_CODES.get(int(code), "Mixed conditions")
            rain_str = f" · {int(rain)}% chance of rain" if rain else ""
            lines.append(f"**{label}, {date}:** {desc} · {high}°F / {low}°F{rain_str}")

        return "\n".join(lines) + "\n\n---\n\n"
    except Exception as exc:
        print(f"[warn] Weather fetch skipped: {exc}")
        return ""


# ---------------------------------------------------------------------------
# 1. Dynamic Temporal Window
# ---------------------------------------------------------------------------
def calculate_weekend_dates():
    """Compute the upcoming Friday->Sunday window as absolute YYYY-MM-DD strings.

    weekday(): Monday=0 ... Friday=4 ... Sunday=6.

    `(4 - weekday) % 7` yields the days until the next Friday and naturally
    clamps to the immediate weekend when run on Thursday (-> tomorrow) or
    Friday (-> today), which is the primary Thursday-night automation case.

    Returns:
        (friday_str, sunday_str, header) where the first two are YYYY-MM-DD
        and `header` is a human-readable range, e.g. "Fri, May 22 - Sun, May 24, 2026".
    """
    now = datetime.datetime.now()
    days_until_friday = (4 - now.weekday()) % 7
    friday = (now + timedelta(days=days_until_friday)).date()
    sunday = friday + timedelta(days=2)

    friday_str = friday.strftime("%Y-%m-%d")
    sunday_str = sunday.strftime("%Y-%m-%d")
    header = (
        f"{friday.strftime('%a, %b %d')} - {sunday.strftime('%a, %b %d, %Y')}"
    )
    return friday_str, sunday_str, header


# ---------------------------------------------------------------------------
# 2. System Instruction Layer
# ---------------------------------------------------------------------------
def build_system_instruction(friday_str, sunday_str, header):
    """Construct the search-driven system instruction for the model."""
    return f"""You are an elite weekend lifestyle concierge for a discerning \
consultant based in {TARGET_CITY}.

MISSION
Search the web right now and compile a premium weekend events digest for {header}.

ACTIVE SEARCH — run these searches before responding:
- "Pittsburgh events this weekend {friday_str}"
- "Pittsburgh live music concerts {friday_str}"
- "Pittsburgh salsa bachata dance social {friday_str}"
- "Pittsburgh food pop-up market festival {friday_str}"
- "Pittsburgh art gallery opening exhibition {friday_str}"
Also check: visitpittsburgh.com, eventbrite.com, bandsintown.com, \
residentadvisor.net, stagepittsburgh.com, mrsmalls.com

TARGET WINDOW
Prioritize events between Friday {friday_str} (5 PM) and Sunday {sunday_str} \
(10 PM) Pittsburgh local time. Include nearby-weekend events if this exact \
window yields limited results.

OUTPUT CONTRACT
Find {EVENTS_PER_CATEGORY} events per category using the priority ladder below. \
If a preferred sub-genre has fewer results, descend to the next tier. \
Present what you find — do NOT refuse to generate the digest.

1. LIVE MUSIC — Heavy Metal / Hardcore → Jazz → Rock → any live performance
2. DANCE — Latin socials (Salsa, Bachata) → dance performances (contemporary, ballet)
3. CULINARY — pop-ups, night markets, food-truck festivals → any dining event
4. VISUAL ARTS — gallery crawls, museum nights → any exhibition or arts event

RULES
- Use only events you discovered through your web search — do not invent them.
- Include a [Source](URL) per event: use the venue site, Eventbrite listing, \
or event-calendar page where you found it. If a specific event page is \
unavailable, link to the venue's homepage or schedule page.
- If an exact time is unconfirmed, note "time TBC" rather than refusing.

FORMAT (Markdown only — no preamble, no sign-off)
One `##` heading per category. List each event as a bullet point.
EVERY bullet MUST end with a clickable [Source](URL) — this is mandatory, no exceptions:
- **Event Name** — Day, Time — Venue, Neighborhood — one-sentence hook. [Source](https://real-url.com)

The Source URL must be the real page where you found the event \
(Eventbrite listing, venue schedule, event-calendar page, etc.). \
Never omit the [Source] link and never use a placeholder URL."""


# ---------------------------------------------------------------------------
# 3. Core Gemini Tool-Calling Layer
# ---------------------------------------------------------------------------
def generate_digest(friday_str, sunday_str, header):
    """Call Gemini 2.5 Flash with Google Search grounding and return the response.

    Retries transient failures up to MAX_API_RETRIES times.
    """
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY (or GOOGLE_API_KEY) is not set in the environment."
        )

    client = genai.Client(api_key=api_key)
    search_tool = types.Tool(google_search=types.GoogleSearch())
    config = types.GenerateContentConfig(
        system_instruction=build_system_instruction(friday_str, sunday_str, header),
        tools=[search_tool],
        temperature=0.4,
    )
    user_prompt = (
        f"Find the best events in {TARGET_CITY} for {header}. "
        "Follow the output contract exactly."
    )

    last_error = None
    for model_id in [MODEL_NAME] + MODEL_FALLBACKS:
        for attempt in range(1, MAX_API_RETRIES + 1):
            try:
                return client.models.generate_content(
                    model=model_id,
                    contents=user_prompt,
                    config=config,
                )
            except Exception as exc:
                last_error = exc
                err_str = str(exc)
                print(f"[warn] {model_id} attempt {attempt}/{MAX_API_RETRIES}: {exc}")
                # 429 quota-exhausted: no point retrying same model
                if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                    print(f"[warn] {model_id} quota exhausted — skipping to next tier")
                    break
                # 404 not-found: wrong model name, skip immediately
                if "404" in err_str or "NOT_FOUND" in err_str:
                    print(f"[warn] {model_id} not found — skipping to next tier")
                    break
                # 503 overloaded: wait longer before retry (15s, 30s, 60s)
                if attempt < MAX_API_RETRIES:
                    wait = 15 * attempt
                    print(f"[info] Waiting {wait}s before retry...")
                    time.sleep(wait)
        print(f"[warn] {model_id} exhausted — trying next model tier...")
    raise RuntimeError(f"All model tiers exhausted. Last error: {last_error}")


def extract_grounding_sources(response):
    """Defensively parse unique (title, url) pairs from grounding metadata."""
    sources = []
    try:
        metadata = response.candidates[0].grounding_metadata
        chunks = getattr(metadata, "grounding_chunks", None) or []
        for chunk in chunks:
            web = getattr(chunk, "web", None)
            uri = getattr(web, "uri", None) if web else None
            if uri:
                title = getattr(web, "title", None) or uri
                sources.append((title, uri))
    except (AttributeError, IndexError, TypeError):
        pass

    seen, unique = set(), []
    for title, uri in sources:
        if uri not in seen:
            seen.add(uri)
            unique.append((title, uri))
    return unique


def _embed_inline_sources(event_text, sources):
    """Second LLM call: inject a [Source](URL) link at the end of each event bullet.

    Google Search grounding puts citations in metadata, not inline. This call
    takes the event bullets and the collected source URLs, and asks the model
    to match each bullet to its most relevant source.  Falls back to original
    text on any error so the pipeline never crashes.
    """
    if not sources:
        return event_text

    sources_block = "\n".join(
        f"{i + 1}. [{title}]({uri})" for i, (title, uri) in enumerate(sources)
    )
    prompt = (
        "You are a citation formatter. Your ONLY job:\n"
        "- For every line that starts with `- **` (event bullets), append ` [Source](URL)` "
        "at the end, choosing the most relevant URL from the numbered list below.\n"
        "- Prefer venue-specific or event-specific URLs over general directories.\n"
        "- Do NOT change any other text, headings, or blank lines.\n"
        "- Return ONLY the modified Markdown — no explanation, no preamble.\n\n"
        f"SOURCE URLs:\n{sources_block}\n\n"
        f"EVENTS MARKDOWN:\n{event_text}"
    )

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    for model_id in [MODEL_NAME] + MODEL_FALLBACKS:
        try:
            resp = client.models.generate_content(model=model_id, contents=prompt)
            enriched = (getattr(resp, "text", None) or "").strip()
            if enriched:
                return enriched
        except Exception as exc:
            print(f"[warn] inline-link call ({model_id}): {exc}")
    return event_text  # graceful fallback


def assemble_digest_body(response, header):
    """Combine the model's Markdown with per-event inline [Source] links."""
    body = (getattr(response, "text", None) or "").strip()
    if not body:
        body = "_No events were returned by the model for this window._"

    header_block = (
        f"# Weekend Concierge - {TARGET_CITY}\n"
        f"### Your curated picks for {header}\n\n"
    )

    sources = extract_grounding_sources(response)
    body = _embed_inline_sources(body, sources)
    return header_block + body


# ---------------------------------------------------------------------------
# 4. Decoupled HTML Email Delivery Module
# ---------------------------------------------------------------------------
def _wrap_in_html_shell(inner_html, header):
    """Wrap converted Markdown in an executive-grade, email-safe HTML shell."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Weekend Concierge - {header}</title>
<style>
  body {{ margin:0; padding:0; background:#f4f5f7;
         font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;
         color:#1a1a2e; line-height:1.55; }}
  .wrap {{ max-width:680px; margin:0 auto; padding:24px 16px; }}
  .card {{ background:#ffffff; border-radius:14px; overflow:hidden;
           box-shadow:0 6px 24px rgba(20,20,40,0.08); }}
  .banner {{ background:linear-gradient(135deg,#1a1a2e 0%,#3a2e5c 100%);
             color:#fff; padding:28px 32px; }}
  .banner h2 {{ margin:0; font-size:13px; letter-spacing:2px;
                text-transform:uppercase; opacity:0.75; font-weight:600; }}
  .banner .range {{ margin:6px 0 0; font-size:22px; font-weight:700; }}
  .content {{ padding:8px 32px 28px; }}
  .content h1 {{ font-size:24px; margin:24px 0 4px; }}
  .content h2 {{ font-size:18px; margin:28px 0 10px; padding-bottom:6px;
                 border-bottom:2px solid #ece9f5; color:#3a2e5c; }}
  .content h3 {{ font-size:15px; color:#555; font-weight:500; margin:2px 0 0; }}
  .content ul {{ padding-left:20px; }}
  .content li {{ margin:8px 0; }}
  .content a {{ color:#6c4ad6; text-decoration:none; font-weight:600; }}
  .content a:hover {{ text-decoration:underline; }}
  .content hr {{ border:0; border-top:1px solid #ece9f5; margin:28px 0; }}
  .footer {{ text-align:center; color:#9a9aa8; font-size:12px; padding:18px; }}
</style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <div class="banner">
        <h2>Weekend Concierge</h2>
        <div class="range">{header}</div>
      </div>
      <div class="content">
        {inner_html}
      </div>
    </div>
    <div class="footer">Automated weekend digest &middot; {TARGET_CITY}</div>
  </div>
</body>
</html>"""


def send_digest_email(body_content, target_date):
    """Render Markdown to HTML and deliver via SMTP, falling back to console.

    Environment keys: EMAIL_SENDER, EMAIL_PASSWORD, EMAIL_RECEIVER.
    If any are missing, the raw digest is printed to the terminal instead.
    """
    sender = os.environ.get("EMAIL_SENDER")
    password = os.environ.get("EMAIL_PASSWORD")
    receiver = os.environ.get("EMAIL_RECEIVER")

    # HTML conversion layer (runs regardless of delivery path).
    inner_html = markdown.markdown(
        body_content, extensions=["extra", "nl2br", "sane_lists"]
    )
    html_content = _wrap_in_html_shell(inner_html, target_date)

    if not (sender and password and receiver):
        print(
            "[info] Email credentials missing (EMAIL_SENDER / EMAIL_PASSWORD / "
            "EMAIL_RECEIVER). Printing digest to console instead.\n"
        )
        print("=" * 72)
        print(body_content)
        print("=" * 72)
        return

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Weekend Concierge - {TARGET_CITY} - {target_date}"
    msg["From"] = sender
    msg["To"] = receiver
    # Plain-text part first, HTML second (clients render the last supported part).
    msg.attach(MIMEText(body_content, "plain", "utf-8"))
    msg.attach(MIMEText(html_content, "html", "utf-8"))

    try:
        with smtplib.SMTP("smtp.gmail.com", 587) as server:
            server.starttls()
            server.login(sender, password)
            server.sendmail(sender, [receiver], msg.as_bytes())
        print(f"[ok] Digest delivered to {receiver}.")
    except Exception as exc:  # delivery failure should never lose the content
        print(f"[error] Email delivery failed: {exc}\nFalling back to console:\n")
        print(body_content)


# ---------------------------------------------------------------------------
# 5. Orchestration / Verification Execution
# ---------------------------------------------------------------------------
def execute_concierge_run():
    """End-to-end run: compute window -> fetch -> assemble -> deliver."""
    print("Weekend Concierge - starting run...")

    friday_str, sunday_str, header = calculate_weekend_dates()
    print(f"Target window: {header}  ({friday_str} -> {sunday_str})")

    try:
        response = generate_digest(friday_str, sunday_str, header)
    except Exception as exc:
        print(f"[fatal] Could not generate the digest: {exc}")
        return

    body = assemble_digest_body(response, header)

    weather = fetch_weather_summary(friday_str, sunday_str)
    if weather:
        body = weather + body

    usage = getattr(response, "usage_metadata", None)
    if usage is not None:
        print(
            "[tokens] prompt="
            f"{getattr(usage, 'prompt_token_count', '?')} "
            f"output={getattr(usage, 'candidates_token_count', '?')} "
            f"total={getattr(usage, 'total_token_count', '?')}"
        )

    send_digest_email(body, header)
    print("Run complete.")


def send_test_email():
    """Email-only self-test: deliver a sample digest WITHOUT calling Gemini.

    Verifies the SMTP path and how the HTML renders in a real inbox before the
    model is wired up. Requires EMAIL_SENDER / EMAIL_PASSWORD / EMAIL_RECEIVER;
    without them it prints to the console exactly like a normal run.
    """
    _, _, header = calculate_weekend_dates()
    sample = f"""# Weekend Concierge - {TARGET_CITY}
### Your curated picks for {header}

> _Sample content - SMTP & HTML render test, not live event data._

## Live Music
- **Steel City Sludge Fest** - Fri 8:00 PM - Mr. Smalls Theatre, Millvale - three local doom/hardcore acts to open the weekend loud. [Source](https://example.com/live-music)
- **Midnight Jazz Quartet** - Sat 9:30 PM - Con Alma, Downtown - late-set bebop with a rotating horn section. [Source](https://example.com/jazz)
- **Riverfront Rock Showcase** - Sun 6:00 PM - Stage AE - regional rock bill on the outdoor stage. [Source](https://example.com/rock)

## Dance
- **Salsa & Bachata Social** - Fri 9:00 PM - Spice Island, Oakland - beginner lesson then open floor. [Source](https://example.com/salsa)
- **Bachata Sensual Night** - Sat 10:00 PM - Bossa Nova, Downtown - DJ-led social into the small hours. [Source](https://example.com/bachata)
- **Contemporary Ballet Matinee** - Sun 2:00 PM - Benedum Center - touring company performance. [Source](https://example.com/ballet)

## Culinary
- **Strip District Night Market** - Fri 6:00 PM - Smallman St - food trucks, makers, and street eats. [Source](https://example.com/market)
- **Taco & Tequila Pop-Up** - Sat 5:00 PM - Federal Galley, North Side - rotating regional taquerias. [Source](https://example.com/tacos)
- **Sunday Food Truck Rally** - Sun 11:00 AM - Schenley Plaza - a dozen trucks on the lawn. [Source](https://example.com/brunch)

## Visual Arts
- **Lawrenceville Gallery Crawl** - Fri 6:00 PM - Butler St corridor - open studios and new exhibitions. [Source](https://example.com/crawl)
- **Warhol Museum After Dark** - Sat 7:00 PM - The Andy Warhol Museum - late hours with live programming. [Source](https://example.com/warhol)
- **Emerging Artists Exhibition** - Sun 1:00 PM - Mattress Factory - immersive installation showcase. [Source](https://example.com/exhibit)
"""
    print("Weekend Concierge - EMAIL SELF-TEST (sample content, no Gemini call)")
    print(f"Target window: {header}")
    send_digest_email(sample, header)


if __name__ == "__main__":
    _load_dotenv()  # pull GEMINI_API_KEY / EMAIL_* from a local .env if present
    # Default: full automated run. `--test-email` exercises only the SMTP /
    # HTML delivery path with sample content (no API key required).
    if "--test-email" in sys.argv:
        send_test_email()
    else:
        execute_concierge_run()
