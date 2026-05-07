# Sequence Deployment Guide

This deploys the product in paper mode:

- Frontend: Netlify or Vercel
- Backend: Render
- Trading: paper only
- Live market reads: Polymarket public API
- AI analysis: Anthropic, optional but recommended
- News context: NewsAPI, optional

## Accounts To Create

### Required

1. GitHub
   - Used to push this repo so Vercel and Render can deploy it.

2. Render
   - Hosts the Python backend API.
   - Backend folder: `sequence-engine-v2`

3. Netlify or Vercel
   - Hosts the React frontend.
   - Frontend folder: `sequence-frontend`

### Recommended For Better Product

4. Anthropic
   - Env var: `ANTHROPIC_API_KEY`
   - Enables actual AI analysis instead of market-price fallback.

5. NewsAPI
   - Env var: `NEWSAPI_KEY`
   - Adds recent news context to market analysis.

### Later, Not Needed For Paper Deploy

6. Polymarket
   - No account/key needed for public market reads.
   - Account/private key only needed later for CLOB trading.

7. Kalshi
   - Needed later for better market data and regulated execution.
   - Start with their demo environment before live trading.

8. Sports odds provider
   - Needed for sportsbook odds aggregation.
   - Start with data feeds, not bet execution.
   - Good candidates: SportsDataIO, Sportradar, The Odds API, OddsPapi.

## Backend Deploy On Render

1. Push this project to GitHub.
2. In Render, create a new Web Service.
3. Select this repo.
4. Set Root Directory:

```text
sequence-engine-v2
```

5. Set Build Command:

```bash
pip install -r requirements.txt
```

6. Set Start Command:

```bash
python3 api.py --host 0.0.0.0
```

7. Add environment variables:

```text
SEQUENCE_ALLOWED_ORIGIN=*
ANTHROPIC_API_KEY=your_anthropic_key
NEWSAPI_KEY=your_newsapi_key
```

8. Deploy.
9. Copy the backend URL, for example:

```text
https://sequence-api.onrender.com
```

10. Check:

```text
https://sequence-api.onrender.com/health
```

Expected:

```json
{"ok": true, "mode": "paper"}
```

## Frontend Deploy On Netlify

1. In Netlify, create a new site from Git.
2. Select the same GitHub repo.
3. Set Base directory:

```text
sequence-frontend
```

4. Netlify reads `netlify.toml`, but confirm:

```text
Build command: npm run build
Publish directory: dist
```

5. Set environment variable:

```text
VITE_SEQUENCE_API_URL=https://sequence-api.onrender.com
```

6. Deploy.
7. Copy the frontend URL, for example:

```text
https://sequence-terminal.netlify.app
```

8. Go back to Render and update:

```text
SEQUENCE_ALLOWED_ORIGIN=https://sequence-terminal.netlify.app
```

9. Redeploy backend.

## Frontend Deploy On Vercel

1. In Vercel, create a new project from the same repo.
2. Set Root Directory:

```text
sequence-frontend
```

3. Set environment variable:

```text
VITE_SEQUENCE_API_URL=https://sequence-api.onrender.com
```

4. Deploy.
5. Copy the frontend URL, for example:

```text
https://sequence-terminal.vercel.app
```

6. Go back to Render and update:

```text
SEQUENCE_ALLOWED_ORIGIN=https://sequence-terminal.vercel.app
```

7. Redeploy backend.

## Local Development

Backend:

```bash
cd sequence-engine-v2
python3 -m pip install -r requirements.txt
python3 api.py
```

Frontend:

```bash
cd sequence-frontend
cp .env.example .env
npm install
npm run dev
```

Open:

```text
http://127.0.0.1:5173
```

## Environment Variables

Backend:

```text
PORT=8765
HOST=0.0.0.0
SEQUENCE_ALLOWED_ORIGIN=https://your-frontend-domain
ANTHROPIC_API_KEY=optional
NEWSAPI_KEY=optional
```

Frontend:

```text
VITE_SEQUENCE_API_URL=https://your-backend-domain
```

## Live Trading Warning

Live trading remains disabled by design. Before enabling live execution, build:

- authenticated venue connectors
- durable database-backed order state
- position reconciliation
- partial-fill handling
- cancel/retry logic
- risk limits per user
- audit logs
- legal/compliance review
