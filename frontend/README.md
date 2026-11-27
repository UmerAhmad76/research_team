# Research Team frontend

React + TypeScript + Vite. Needs Node 20.19+ or 22.12+, and the backend running.

```bash
npm install
cp .env.example .env     # Windows: copy .env.example .env  (skip if .env already exists)
npm run dev              # http://localhost:3000
```

Open `http://localhost:3000`, not `127.0.0.1:3000`: the backend's default `CORS_ORIGINS`
allows only the `localhost` address. `VITE_API_URL` sets the backend address.

`npm run build` type-checks and writes static files to `dist/`. `VITE_API_URL` is read at
build time. For a deployed site, add its address to the backend's `CORS_ORIGINS`.

The sign-in token is kept in `sessionStorage`. Report content is rendered without raw
HTML or images. For production, also serve the site with a Content-Security-Policy.
