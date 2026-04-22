"""
Elmeeda Breakdown Triage — FastAPI backend.

ElevenLabs Conversational AI calls the three /api/tools/* webhooks during driver calls.
The dashboard at GET / polls GET /api/tickets every 2s to show tickets landing live.

TODO (production): verify ElevenLabs webhook signatures on all tool endpoints.
TODO (production): lock CORS to ElevenLabs origin IPs.
"""

import json
import os
import random
import sqlite3
import string
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI(title="Elmeeda Triage Backend")

# ---------------------------------------------------------------------------
# CORS — permissive for prototype; production would lock to ElevenLabs IPs
# and verify webhook signatures.
# ---------------------------------------------------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# SQLite persistence
# ---------------------------------------------------------------------------
DB_PATH = os.getenv("DB_PATH", "/tmp/fleet_triage.db")


def _init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                id                    INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id             TEXT NOT NULL,
                created_at            TEXT NOT NULL,
                truck_id              TEXT NOT NULL,
                primary_symptom       TEXT NOT NULL,
                symptom_category      TEXT NOT NULL,
                diagnostic_answers_json TEXT NOT NULL,
                severity              TEXT NOT NULL,
                recommended_action    TEXT NOT NULL,
                notes                 TEXT
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_created_at ON tickets (created_at DESC)"
        )
        conn.commit()


_init_db()


@contextmanager
def _db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _row_to_ticket(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["diagnostic_answers"] = json.loads(d.pop("diagnostic_answers_json"))
    d.pop("id", None)
    return d


# ---------------------------------------------------------------------------
# Static data
# ---------------------------------------------------------------------------

TRUCK_DB: dict[str, dict] = {
    "TRK-001": {
        "truck_id": "TRK-001",
        "make": "Freightliner",
        "model": "Cascadia",
        "year": 2021,
        "mileage": 487_203,
        "recent_maintenance": [
            {"date": "2026-03-15", "service": "Oil change & filter replacement"},
            {"date": "2026-01-28", "service": "Brake pad inspection — passed"},
        ],
        "active_fault_codes": ["SPN 3226 — Aftertreatment SCR system"],
    },
    "TRK-002": {
        "truck_id": "TRK-002",
        "make": "Kenworth",
        "model": "T680",
        "year": 2019,
        "mileage": 712_540,
        "recent_maintenance": [
            {"date": "2026-04-01", "service": "Tire rotation and alignment"},
            {"date": "2025-12-10", "service": "Transmission fluid service"},
        ],
        "active_fault_codes": [],
    },
    "TRK-003": {
        "truck_id": "TRK-003",
        "make": "Peterbilt",
        "model": "579",
        "year": 2022,
        "mileage": 321_887,
        "recent_maintenance": [
            {"date": "2026-04-10", "service": "Full DOT inspection — passed"},
        ],
        "active_fault_codes": ["SPN 100 — Engine oil pressure low"],
    },
}

SymptomCategory = Literal[
    "brakes", "engine", "tires", "air_system", "electrical", "drivetrain", "other"
]

Severity = Literal[
    "PULL_OVER_NOW",
    "STOP_AT_NEXT_EXIT",
    "CONTINUE_TO_NEXT_SERVICE",
    "LOG_AND_CONTINUE",
]

SYMPTOM_GUIDANCE: dict[str, dict] = {
    "brakes": {
        "category": "brakes",
        "diagnostic_questions": [
            "Are you hearing grinding, squealing, or a loud bang when braking?",
            "Is the brake pedal feel soft, spongy, or sinking to the floor?",
            "Is the truck pulling hard to one side when you apply the brakes?",
            "Are any brake warning lights or ABS lights on the dash?",
            "Do you smell burning near the wheels after braking?",
        ],
        "severity_signals": {
            "PULL_OVER_NOW": [
                "Complete brake failure or pedal to the floor",
                "Loud grinding with vehicle pulling violently to one side",
                "Visible smoke or fire from wheel area",
                "Air pressure warning light combined with brake fade",
            ],
            "STOP_AT_NEXT_EXIT": [
                "Consistent grinding noise on every brake application",
                "Pedal feels soft or spongy",
                "Moderate pull to one side under braking",
                "ABS light on with degraded braking performance",
            ],
            "CONTINUE_TO_NEXT_SERVICE": [
                "Occasional mild squeal at low speeds only",
                "ABS light on but brakes feel normal",
                "Slight vibration during braking without pull",
            ],
            "LOG_AND_CONTINUE": [
                "Brief squeal that goes away immediately",
                "Warning indicator reset and brakes feel normal",
            ],
        },
    },
    "engine": {
        "category": "engine",
        "diagnostic_questions": [
            "Is the check engine light on, and is it solid or flashing?",
            "Have you noticed any loss of power or the engine going into limp mode?",
            "Is the engine temperature gauge in the red or rising unusually fast?",
            "Are you seeing any smoke from the exhaust — and what color?",
            "Do you hear any knocking, ticking, or unusual sounds from the engine?",
        ],
        "severity_signals": {
            "PULL_OVER_NOW": [
                "Engine temperature in the red",
                "Loud knocking from the engine",
                "White smoke with coolant smell (head gasket/coolant loss)",
                "Oil pressure warning light on",
            ],
            "STOP_AT_NEXT_EXIT": [
                "Flashing check engine light",
                "Significant power loss or limp mode active",
                "Black smoke under load",
            ],
            "CONTINUE_TO_NEXT_SERVICE": [
                "Solid check engine light, no performance change",
                "Minor power fluctuation on grades",
            ],
            "LOG_AND_CONTINUE": [
                "Intermittent fault code that cleared itself",
            ],
        },
    },
    "tires": {
        "category": "tires",
        "diagnostic_questions": [
            "Can you see a blowout, flat, or visible damage to any tire?",
            "Is the truck pulling to one side while driving straight?",
            "Do you feel vibration through the steering wheel or cab?",
            "Have you checked tire pressure recently?",
            "Are any tires visibly low or bulging on the sidewall?",
        ],
        "severity_signals": {
            "PULL_OVER_NOW": [
                "Blowout on a steer axle tire",
                "Tire chunks visible on roadway from your truck",
                "Loss of steering control",
            ],
            "STOP_AT_NEXT_EXIT": [
                "Flat or severely low tire on drive or trailer axle",
                "Visible sidewall bulge or cord showing",
            ],
            "CONTINUE_TO_NEXT_SERVICE": [
                "Slow leak — pressure low but not flat",
                "Moderate vibration without handling change",
            ],
            "LOG_AND_CONTINUE": [
                "Tire pressure slightly below spec but within safe range",
            ],
        },
    },
    "air_system": {
        "category": "air_system",
        "diagnostic_questions": [
            "Is the low air pressure warning light or buzzer active?",
            "Can you hear an air leak — hissing sound from under the cab or trailer?",
            "What does your primary air gauge read right now in PSI?",
            "Is the air gauge pressure dropping while you're stationary?",
            "Did the spring brakes (parking brakes) apply on their own?",
        ],
        "severity_signals": {
            "PULL_OVER_NOW": [
                "Spring brakes have applied while moving",
                "Air pressure below 60 PSI and still dropping",
                "Complete loss of air pressure",
            ],
            "STOP_AT_NEXT_EXIT": [
                "Slow air leak with gauge dropping over time",
                "Low air warning buzzer active",
                "Pressure between 60–80 PSI and not recovering",
            ],
            "CONTINUE_TO_NEXT_SERVICE": [
                "Minor air leak, pressure stable at safe levels (above 90 PSI)",
            ],
            "LOG_AND_CONTINUE": [
                "Compressor cycling more than normal but pressure holding above 100 PSI",
            ],
        },
    },
    "electrical": {
        "category": "electrical",
        "diagnostic_questions": [
            "Which warning lights are on the dash?",
            "Are any exterior lights — headlights, brake lights, markers — out?",
            "Is the battery or alternator gauge reading low?",
            "Is there any smell of burning plastic or an electrical burning smell?",
        ],
        "severity_signals": {
            "PULL_OVER_NOW": [
                "Burning electrical smell or visible wiring smoke",
                "Complete loss of instrument cluster or dash power",
            ],
            "STOP_AT_NEXT_EXIT": [
                "Brake lights or turn signals non-functional",
                "Alternator warning light on — battery draining",
            ],
            "CONTINUE_TO_NEXT_SERVICE": [
                "Non-critical marker or running light out",
                "Single dash warning light with no performance impact",
            ],
            "LOG_AND_CONTINUE": [
                "Intermittent gauge flicker that self-resolved",
            ],
        },
    },
    "drivetrain": {
        "category": "drivetrain",
        "diagnostic_questions": [
            "Are you having trouble shifting gears or is the transmission slipping?",
            "Do you hear clunking or grinding from under the truck while moving?",
            "Is there a vibration that increases with vehicle speed?",
            "Have you noticed any fluid on the ground under the truck?",
        ],
        "severity_signals": {
            "PULL_OVER_NOW": [
                "Complete loss of drive — truck won't move",
                "Loud grinding with loss of power transfer",
                "Driveshaft vibration severe enough to affect vehicle control",
            ],
            "STOP_AT_NEXT_EXIT": [
                "Transmission stuck in one gear and will not shift",
                "Significant fluid leak from differential or transmission",
            ],
            "CONTINUE_TO_NEXT_SERVICE": [
                "Hard shifts but otherwise functional",
                "Minor vibration at highway speed without handling change",
            ],
            "LOG_AND_CONTINUE": [
                "Occasional difficulty finding a gear that self-resolved",
            ],
        },
    },
    "other": {
        "category": "other",
        "diagnostic_questions": [
            "Can you describe the symptom in as much detail as possible?",
            "When did you first notice this issue?",
            "Does the symptom change with speed, load, or outside temperature?",
            "Is there any warning light associated with this issue?",
        ],
        "severity_signals": {
            "PULL_OVER_NOW": [
                "Any issue that makes the truck unsafe or uncontrollable",
            ],
            "STOP_AT_NEXT_EXIT": [
                "Rapidly worsening symptom",
                "Unusual sounds or smells that started suddenly",
            ],
            "CONTINUE_TO_NEXT_SERVICE": [
                "Stable, non-safety-critical anomaly",
            ],
            "LOG_AND_CONTINUE": [
                "Minor inconvenience with no safety impact",
            ],
        },
    },
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ticket_id() -> str:
    chars = string.ascii_uppercase + string.digits
    return "TKT-" + "".join(random.choices(chars, k=6))


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Tool webhooks
# ---------------------------------------------------------------------------


class TruckContextRequest(BaseModel):
    truck_id: str


@app.post("/api/tools/get_truck_context")
def get_truck_context(body: TruckContextRequest):
    truck = TRUCK_DB.get(body.truck_id)
    if not truck:
        raise HTTPException(
            status_code=404,
            detail=f"Truck {body.truck_id} not found in fleet.",
        )
    return truck


class SymptomGuidanceRequest(BaseModel):
    category: SymptomCategory


@app.post("/api/tools/lookup_symptom_guidance")
def lookup_symptom_guidance(body: SymptomGuidanceRequest):
    guidance = SYMPTOM_GUIDANCE.get(body.category)
    if not guidance:
        # Shouldn't happen given the Literal type, but be safe.
        raise HTTPException(status_code=400, detail=f"Unknown category: {body.category}")
    return guidance


class DiagnosticAnswer(BaseModel):
    question: str
    answer: str


class CreateTicketRequest(BaseModel):
    truck_id: str
    primary_symptom: str
    symptom_category: SymptomCategory
    diagnostic_answers: list[DiagnosticAnswer]
    severity: Severity
    recommended_action: str
    notes: str | None = None


@app.post("/api/tools/create_maintenance_ticket")
def create_maintenance_ticket(body: CreateTicketRequest):
    tid = _ticket_id()
    created_at = datetime.now(timezone.utc).isoformat()
    answers_json = json.dumps([a.model_dump() for a in body.diagnostic_answers])

    with _db() as conn:
        conn.execute(
            """
            INSERT INTO tickets
              (ticket_id, created_at, truck_id, primary_symptom, symptom_category,
               diagnostic_answers_json, severity, recommended_action, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tid,
                created_at,
                body.truck_id,
                body.primary_symptom,
                body.symptom_category,
                answers_json,
                body.severity,
                body.recommended_action,
                body.notes,
            ),
        )
        conn.commit()

    print(f"[TICKET] {tid} | {body.severity} | {body.truck_id} | {body.primary_symptom}")
    return {"ticket_id": tid, "status": "created", "created_at": created_at}


# ---------------------------------------------------------------------------
# Tickets API (dashboard polling)
# ---------------------------------------------------------------------------


@app.get("/api/tickets")
def get_tickets():
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM tickets ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
    return [_row_to_ticket(r) for r in rows]


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Fleet Triage — Live Feed</title>
<style>
*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

:root {
  --bg:       #0d0f12;
  --surface:  #13161b;
  --surface2: #1a1e26;
  --border:   #232830;
  --text:     #c9d1d9;
  --muted:    #4a5568;
  --accent:   #58a6ff;
  --green:    #3fb950;
  --red:      #f85149;
  --amber:    #d29922;
  --blue:     #388bfd;
  --gray:     #6e7681;
  font-size: 13px;
}

body {
  background: var(--bg);
  color: var(--text);
  font-family: 'SF Mono', 'JetBrains Mono', 'Menlo', 'Courier New', monospace;
  min-height: 100vh;
}

/* ── Top bar ── */
.topbar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 24px;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  position: sticky;
  top: 0;
  z-index: 10;
}

.topbar-title {
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.15em;
  text-transform: uppercase;
  color: var(--accent);
  flex: 1;
}

.live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--green);
  box-shadow: 0 0 6px var(--green);
  animation: pulse-dot 2s ease-in-out infinite;
  flex-shrink: 0;
}

@keyframes pulse-dot {
  0%, 100% { opacity: 1; box-shadow: 0 0 6px var(--green); }
  50%       { opacity: 0.4; box-shadow: none; }
}

.last-update {
  font-size: 11px;
  color: var(--muted);
  letter-spacing: 0.05em;
}

/* ── Stats row ── */
.stats {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 1px;
  background: var(--border);
  border-bottom: 1px solid var(--border);
}

.stat-card {
  background: var(--surface);
  padding: 14px 20px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.stat-label {
  font-size: 10px;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--muted);
}

.stat-count {
  font-size: 28px;
  font-weight: 700;
  line-height: 1;
  color: var(--gray);
}

.stat-card.s-pull   .stat-count { color: var(--red); }
.stat-card.s-stop   .stat-count { color: var(--amber); }
.stat-card.s-continue .stat-count { color: var(--blue); }
.stat-card.s-log    .stat-count { color: var(--gray); }

/* ── Feed ── */
.feed {
  padding: 20px 24px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-width: 960px;
}

.empty-state {
  color: var(--muted);
  text-align: center;
  padding: 80px 0;
  letter-spacing: 0.08em;
  font-size: 12px;
}

.empty-state::before {
  display: block;
  content: '◌';
  font-size: 32px;
  margin-bottom: 12px;
  opacity: 0.3;
}

/* ── Ticket card ── */
.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-left: 3px solid var(--gray);
  cursor: pointer;
  animation: slide-in 0.25s cubic-bezier(0.16, 1, 0.3, 1);
  transition: border-color 0.15s, background 0.15s;
}

.card:hover { background: var(--surface2); }

@keyframes slide-in {
  from { opacity: 0; transform: translateY(-10px); }
  to   { opacity: 1; transform: translateY(0); }
}

.card[data-sev="PULL_OVER_NOW"]          { border-left-color: var(--red); }
.card[data-sev="STOP_AT_NEXT_EXIT"]      { border-left-color: var(--amber); }
.card[data-sev="CONTINUE_TO_NEXT_SERVICE"] { border-left-color: var(--blue); }
.card[data-sev="LOG_AND_CONTINUE"]       { border-left-color: var(--gray); }

.card-main {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 16px;
  flex-wrap: wrap;
}

.badge {
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.08em;
  padding: 2px 7px;
  border-radius: 3px;
  text-transform: uppercase;
  white-space: nowrap;
  flex-shrink: 0;
}

.badge-PULL_OVER_NOW          { background: var(--red);   color: #fff; animation: badge-pulse 1.2s ease-in-out infinite; }
.badge-STOP_AT_NEXT_EXIT      { background: var(--amber); color: #000; }
.badge-CONTINUE_TO_NEXT_SERVICE { background: #1c3251; color: var(--blue); }
.badge-LOG_AND_CONTINUE       { background: #1c2026; color: var(--gray); }

@keyframes badge-pulse {
  0%, 100% { opacity: 1; }
  50%       { opacity: 0.55; }
}

.card-meta {
  display: flex;
  flex-direction: column;
  gap: 3px;
  flex: 1;
  min-width: 0;
}

.card-top {
  display: flex;
  align-items: center;
  gap: 10px;
}

.truck-id   { color: var(--accent); font-size: 12px; font-weight: 600; }
.ticket-id  { color: var(--muted);  font-size: 11px; }
.ts         { margin-left: auto; color: var(--muted); font-size: 11px; white-space: nowrap; }

.symptom { font-size: 13px; color: #e6edf3; margin-top: 2px; }
.action  { font-size: 11px; color: var(--muted); margin-top: 2px; }
.action::before { content: '→ '; }

/* ── Expandable Q&A ── */
.card-detail {
  display: none;
  border-top: 1px solid var(--border);
  padding: 12px 16px;
  background: var(--surface2);
}

.card.open .card-detail { display: block; }

.qa-pair { margin-bottom: 8px; }
.qa-pair:last-child { margin-bottom: 0; }
.qa-q { font-size: 11px; color: var(--muted); margin-bottom: 2px; }
.qa-a { font-size: 12px; color: var(--text); padding-left: 10px; border-left: 2px solid var(--border); }
.note-row { font-size: 11px; color: var(--muted); margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--border); }
.note-row span { color: var(--text); }
</style>
</head>
<body>

<div class="topbar">
  <div class="live-dot"></div>
  <div class="topbar-title">Fleet Triage — Live Feed</div>
  <div class="last-update" id="last-update">connecting…</div>
</div>

<div class="stats">
  <div class="stat-card s-pull">
    <div class="stat-label">Pull Over Now</div>
    <div class="stat-count" id="cnt-PULL_OVER_NOW">0</div>
  </div>
  <div class="stat-card s-stop">
    <div class="stat-label">Stop at Next Exit</div>
    <div class="stat-count" id="cnt-STOP_AT_NEXT_EXIT">0</div>
  </div>
  <div class="stat-card s-continue">
    <div class="stat-label">Continue to Service</div>
    <div class="stat-count" id="cnt-CONTINUE_TO_NEXT_SERVICE">0</div>
  </div>
  <div class="stat-card s-log">
    <div class="stat-label">Log &amp; Continue</div>
    <div class="stat-count" id="cnt-LOG_AND_CONTINUE">0</div>
  </div>
</div>

<div class="feed" id="feed">
  <div class="empty-state" id="empty">Waiting for the first triage call…</div>
</div>

<script>
const SEV_LABEL = {
  PULL_OVER_NOW:           'Pull Over Now',
  STOP_AT_NEXT_EXIT:       'Stop at Next Exit',
  CONTINUE_TO_NEXT_SERVICE:'Continue to Service',
  LOG_AND_CONTINUE:        'Log & Continue',
};

let known = new Set();

function rel(iso) {
  const s = Math.floor((Date.now() - new Date(iso)) / 1000);
  if (s < 60)   return s + 's ago';
  if (s < 3600) return Math.floor(s / 60) + 'm ago';
  return Math.floor(s / 3600) + 'h ago';
}

function esc(s) {
  return String(s)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;');
}

function buildCard(t) {
  const qa = (t.diagnostic_answers || []).map(a => `
    <div class="qa-pair">
      <div class="qa-q">${esc(a.question)}</div>
      <div class="qa-a">${esc(a.answer)}</div>
    </div>`).join('');

  const note = t.notes
    ? `<div class="note-row">note: <span>${esc(t.notes)}</span></div>`
    : '';

  const detail = (qa || note)
    ? `<div class="card-detail">${qa}${note}</div>`
    : '';

  return `
<div class="card" data-sev="${t.severity}" id="c-${t.ticket_id}" onclick="this.classList.toggle('open')">
  <div class="card-main">
    <span class="badge badge-${t.severity}">${SEV_LABEL[t.severity] || t.severity}</span>
    <div class="card-meta">
      <div class="card-top">
        <span class="truck-id">${esc(t.truck_id)}</span>
        <span class="ticket-id">${esc(t.ticket_id)}</span>
        <span class="ts" data-iso="${t.created_at}">${rel(t.created_at)}</span>
      </div>
      <div class="symptom">${esc(t.primary_symptom)}</div>
      <div class="action">${esc(t.recommended_action)}</div>
    </div>
  </div>
  ${detail}
</div>`;
}

function updateStats(tickets) {
  const counts = { PULL_OVER_NOW: 0, STOP_AT_NEXT_EXIT: 0, CONTINUE_TO_NEXT_SERVICE: 0, LOG_AND_CONTINUE: 0 };
  tickets.forEach(t => { if (t.severity in counts) counts[t.severity]++; });
  Object.entries(counts).forEach(([k, v]) => {
    const el = document.getElementById('cnt-' + k);
    if (el) el.textContent = v;
  });
}

function updateTimestamps() {
  document.querySelectorAll('[data-iso]').forEach(el => {
    el.textContent = rel(el.dataset.iso);
  });
}

async function poll() {
  try {
    const res = await fetch('/api/tickets');
    if (!res.ok) throw new Error(res.status);
    const tickets = await res.json();

    document.getElementById('last-update').textContent =
      'updated ' + new Date().toLocaleTimeString();

    updateStats(tickets);

    const feed  = document.getElementById('feed');
    const empty = document.getElementById('empty');
    const fresh = tickets.filter(t => !known.has(t.ticket_id));

    if (fresh.length > 0) {
      if (empty) empty.remove();
      fresh.forEach(t => {
        known.add(t.ticket_id);
        feed.insertAdjacentHTML('afterbegin', buildCard(t));
      });
    } else if (tickets.length === 0 && !document.getElementById('empty')) {
      feed.insertAdjacentHTML('afterbegin',
        '<div class="empty-state" id="empty">Waiting for the first triage call…</div>');
    }
  } catch (_) {
    document.getElementById('last-update').textContent = 'disconnected';
  }
}

poll();
setInterval(poll, 2000);
setInterval(updateTimestamps, 5000);
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def dashboard():
    return DASHBOARD_HTML
