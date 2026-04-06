# QueueLess

QueueLess is a Flask + SQLite digital token and queue management application with user and admin portals.

## Features

- Digital token generation with service category and VIP priority.
- Live queue updates and token lookup.
- Admin operations: call next, complete, pause/resume/cancel/reschedule, promote VIP, reset queue.
- Analytics, alerts, staffing recommendation, and data export.

## Local Run

1. Create and activate a virtual environment.
2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Copy environment template and set secrets:

```bash
cp .env.example .env
```

4. Run app:

```bash
python app.py
```

Open:
- User portal: http://localhost:5000/
- Admin portal: http://localhost:5000/admin

## Production Deployment

### Environment Variables

Set these environment variables in your hosting platform:

- `QUEUELESS_SECRET_KEY` (required, long random string)
- `QUEUELESS_ADMIN_USERNAME`
- `QUEUELESS_ADMIN_PASSWORD`
- `QUEUELESS_DEBUG=0`
- `QUEUELESS_COOKIE_SECURE=1` (when HTTPS is enabled)
- `PORT` (provided by most platforms)

### Linux Deploy (Render/Railway/Heroku)

The project includes a `Procfile`:

```text
web: gunicorn --workers 2 --threads 4 --timeout 120 --bind 0.0.0.0:${PORT:-5000} wsgi:app
```

### Windows Server Deploy

Use Waitress:

```bash
python -m waitress --listen=0.0.0.0:5000 app:app
```

## Health Check

Use this endpoint for uptime/health checks:

- `GET /api/health`

## Notes

- SQLite is suitable for small to medium workloads. For high traffic, migrate to PostgreSQL.
- Default admin credentials should always be changed using environment variables.
