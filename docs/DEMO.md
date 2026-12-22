# Demo mode

A self-contained demo of the read-only HR viewing panel, filled with entirely
fictional, auto-generated data. It needs no `.env`, no credentials, no
collectors and no resume files, so it is safe to run and screenshot anywhere.

## Run

```
docker compose -f docker-compose.demo.yml up --build
```

Open `http://127.0.0.1:5000` and sign in with `demo` / `demo` (also shown on the
login page). Stop it with `docker compose -f docker-compose.demo.yml down`.

## What it shows

- Three fictional companies, each with JobVision postings, e-estekhdam postings
  and Divar conversations, plus resumes and their HR-filter status.
- A "demo" banner on every page. Resume download links are hidden.

## How it works

- `PANEL_DEMO=1` makes `panel/app.py` use the fictional company names and the banner.
- `panel/demo_seed.py` creates only the three tables the panel reads and fills them
  with random Persian names, titles and dates. It refuses to run without
  `PANEL_DEMO=1` and only inserts into tables that are still empty.
- The database is throw-away (`tmpfs`) and re-seeded on every start.

## Showing it publicly

Run it behind your own host only if you accept that anyone with the link can sign
in with the published demo login. By default it binds to `127.0.0.1` only; set
`DEMO_BIND=0.0.0.0` to expose it deliberately.
