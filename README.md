# Sequence Terminal Frontend

Vite React app for the Sequence paper-trading terminal.

## Local Run

```bash
cp .env.example .env
npm install
npm run dev
```

Open:

```text
http://127.0.0.1:5173
```

The backend must be running at the URL in `VITE_SEQUENCE_API_URL`.

## Deploy To Netlify

1. Create a Netlify site from this folder.
2. Set the base directory:

```text
sequence-frontend
```

3. Netlify will read `netlify.toml`, but confirm:

```text
Build command: npm run build
Publish directory: dist
```

4. Set the environment variable:

```text
VITE_SEQUENCE_API_URL=https://YOUR-SEQUENCE-API.onrender.com
```

5. Deploy.

After deploy, update the backend's `SEQUENCE_ALLOWED_ORIGIN` to the Netlify URL.

## Deploy To Vercel

1. Create a Vercel project from this folder.
2. Set the environment variable:

```text
VITE_SEQUENCE_API_URL=https://YOUR-SEQUENCE-API.onrender.com
```

3. Deploy.

After deploy, update the backend's `SEQUENCE_ALLOWED_ORIGIN` to the Vercel URL.
