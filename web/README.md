# AI Research Assistant: web app

Next.js (App Router, TypeScript, Tailwind) chat UI for the RAG API in the parent folder.
The browser calls the API directly (no Next.js proxy), so per-visitor rate limiting sees real client IPs.

## Run locally
```
cp .env.example .env.local   # set NEXT_PUBLIC_API_URL (defaults to http://127.0.0.1:8000 in dev)
npm install
npm run dev                  # http://localhost:3000
```
Start the API first (`uv run uvicorn app.main:app` in the parent folder).

## Checks
```
npm run lint && npm run typecheck && npm test && npm run build
```

## Deploy (Vercel)
1. Import the repo, set **Root Directory** to `web`.
2. Add the environment variable `NEXT_PUBLIC_API_URL` = your API URL (no trailing slash). It is read at build time.
3. Add the Vercel URL to `ALLOWED_ORIGINS` in the API's `fly.toml` and redeploy the API.
