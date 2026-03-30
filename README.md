# AI Reminder Agent

An AI-powered SMS reminder app built with Python, Claude, Twilio, SQLite, and Flask.

## Features
- Natural language reminder scheduling ("remind me every Monday at 9am to review my goals")
- Claude AI parses your input into a cron schedule
- Twilio sends the SMS reminders
- SQLite stores all reminders persistently
- Web dashboard to add, pause, delete, and test reminders
- SMS log history

---

## Setup

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Set environment variables
Copy `.env.example` to `.env` and fill in your keys:
```bash
cp .env.example .env
```

Then either:
- Edit `.env` and load with: `export $(cat .env | xargs)`
- Or set them manually in your terminal:

```bash
export ANTHROPIC_API_KEY=your_key
export TWILIO_ACCOUNT_SID=ACxxx
export TWILIO_AUTH_TOKEN=your_token
export TWILIO_FROM_NUMBER=+1234567890
export MY_PHONE_NUMBER=+61400000000
```

### 3. Get your API keys

**Anthropic (Claude):**
- Sign up at https://console.anthropic.com
- Create an API key

**Twilio (SMS):**
- Sign up at https://www.twilio.com (free trial available)
- Get a phone number — this is your `TWILIO_FROM_NUMBER`
- Copy your Account SID and Auth Token from the dashboard

### 4. Run the app
```bash
python app.py
```

Open http://localhost:5000 in your browser.

---

## Usage

Type a natural language reminder in the dashboard, for example:
- `Remind me to drink water every day at 9am`
- `Check my emails every weekday at 8:30am`
- `Weekly team meeting reminder every Monday at 10am`
- `Take medication every day at 8am and 8pm`

The AI will parse the schedule and start sending SMS reminders automatically.

---

## Deploying (always-on)

To keep reminders running 24/7, deploy to:
- **Railway** (railway.app) — easiest, free tier available
- **Render** (render.com) — free tier available
- **Fly.io** — free tier available
- A VPS (DigitalOcean, Hetzner, etc.)

Set the same environment variables in your hosting platform's settings.
