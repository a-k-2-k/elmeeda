# Elmeeda Breakdown Triage — Voice Agent Backend

FastAPI backend for a voice-based truck breakdown triage system. ElevenLabs Conversational AI calls truck drivers, triages symptoms via three webhook tools, and dispatches structured maintenance tickets visible on a live ops dashboard.

## Architecture

```
Driver call → Twilio → ElevenLabs Agent → POST /api/tools/* (this backend)
                                                        ↓
                                              In-memory ticket list
                                                        ↓
                                              GET /api/tickets (dashboard polling)
```

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/healthz` | Railway health check |
| POST | `/api/tools/get_truck_context` | Returns truck info by truck_id |
| POST | `/api/tools/lookup_symptom_guidance` | Returns diagnostic questions + severity signals by category |
| POST | `/api/tools/create_maintenance_ticket` | Creates a ticket, returns ticket_id |
| GET | `/api/tickets` | Returns all tickets, newest first (dashboard polling) |
| GET | `/` | Live ops dashboard HTML |

## Run locally

```bash
pip install -r requirements.txt
uvicorn main:app --reload
```

Dashboard: http://localhost:8000  
API docs: http://localhost:8000/docs

## Deploy to Railway

1. Push this repo to GitHub.
2. Create a new Railway project → "Deploy from GitHub repo".
3. Railway auto-detects `railway.json` — no extra config needed.
4. Set the public URL in your ElevenLabs agent tool configurations once Railway assigns a domain.

## ElevenLabs tool config

Each tool webhook URL should point to your Railway public URL:

- `POST https://<your-domain>/api/tools/get_truck_context`
- `POST https://<your-domain>/api/tools/lookup_symptom_guidance`
- `POST https://<your-domain>/api/tools/create_maintenance_ticket`

No auth headers required (prototype). Production would verify ElevenLabs webhook signatures.
