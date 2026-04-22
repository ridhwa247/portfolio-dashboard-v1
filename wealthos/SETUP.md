# WealthOS — Quick Start

## What you get
Three URLs from one Python file:
- `localhost:5000/`              → Advisor dashboard (all clients, AUM summary)
- `localhost:5000/client/xyz`   → Client portal (shareable link, live prices)
- `localhost:5000/input`        → Data entry (add any client, any holding type)

## Setup (5 minutes)

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Run
python app.py

# 3. Open browser
open http://localhost:5000
```

A demo client "xyz" is created automatically on first run.

## Adding a new client

1. Go to `localhost:5000/input`
2. Set the client slug (e.g. `sharma_family`)
3. Fill in: profile → equities → mutual funds → FDs → SIPs/SWPs → insurance
4. Click "Save all changes"
5. Share link: `yourdomain.com/client/sharma_family`

## How live prices work

- **Stocks**: yfinance → Yahoo Finance (NSE) — fetched automatically, cached 1 hour
- **MF NAVs**: AMFI official file — fetched automatically, cached 1 hour
- **No API keys needed** for either source

## Adding a new stock symbol

In `app.py`, `fetch_nse_prices()` automatically appends `.NS` to any symbol.
The symbol you enter in the input form should match the NSE ticker:
- HDFCBANK, RELIANCE, TCS, INFY, etc.

## Deploying to the internet (so clients can access their link)

### Option A: Railway.app (free, easiest)
```bash
# Install Railway CLI
npm install -g @railway/cli
railway login
railway init
railway up
```

### Option B: Render.com (free tier)
1. Push this folder to a GitHub repo
2. Go to render.com → New Web Service → Connect repo
3. Build command: `pip install -r requirements.txt`
4. Start command: `gunicorn app:app`
5. Done — you get a URL like `https://wealthos-xyz.onrender.com`

### Option C: Your own server (VPS)
```bash
pip install gunicorn
gunicorn app:app --bind 0.0.0.0:5000 --workers 2
# Put nginx in front for HTTPS
```

## Data storage

Client data is stored as JSON files in `data/clients/`:
- `data/clients/xyz.json`
- `data/clients/sharma_family.json`
- etc.

**To back up**: copy the entire `data/` folder.
**To migrate to a database later**: read these JSON files and insert into Supabase/PostgreSQL.

## File structure
```
wealthos/
├── app.py                  ← Everything: routes, calculations, price fetching
├── requirements.txt
├── SETUP.md
├── templates/
│   ├── advisor.html        ← All-clients dashboard
│   ├── client.html         ← Individual client portal
│   └── input.html          ← Data entry form
└── data/
    └── clients/
        └── xyz.json        ← One file per client
```
