# Browser test for the new-subscriber page

Not collected by pytest (needs Playwright + Chromium). Never point it at a real
database: run a throwaway copy of the app on SQLite.

```bash
# copy the app without .env, seed a test DB, start it on a spare port
cp -r . /tmp/e2eapp && rm -f /tmp/e2eapp/.env && cd /tmp/e2eapp
export DATABASE_URL=sqlite+aiosqlite:///./e2e.db SECRET_KEY=$(python -c "print('b'*40)") ENVIRONMENT=development
python tests/e2e/seed_e2e_db.py
uvicorn main:app --port 8097 &
# TODAY = Cairo date, NEXT = end of next month, LEFT = days left in this month (incl. today)
python tests/e2e/subscription_form_e2e.py /tmp/shots 2026-11-30 2026-12-31 1
```

Renewal page (same seed, fresh DB):

```bash
python tests/e2e/renewal_form_e2e.py /tmp/shots 2026-11-30
```
