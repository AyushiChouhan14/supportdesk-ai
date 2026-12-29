# Auth

[Back to README](../README.md)

Sign in at http://localhost:3000/login with the store ID `drapeo` or `saanjh`, or create a customer account at http://localhost:3000/signup. Customers land on `/account`, agents on `/agent` and admins on `/admin`. Admins add agents at `/admin/agents`.

- Passwords are hashed with Argon2id. Hash and verify run off the event loop, with at most `PASSWORD_HASH_MAX_CONCURRENCY` jobs at once. Emails are stored lowercase and are unique per store.
- `POST /auth/login` returns a 15-minute JWT access token, which the browser keeps in memory only. It also sets an httpOnly, `SameSite=Strict` refresh cookie scoped to `/api/auth`.
- Every `POST /auth/refresh` rotates the refresh token. If an already-rotated token is presented again, the whole session is revoked. `POST /auth/logout` revokes the session and clears the cookie.
- Each request re-reads the user's role from the database, so a demoted user loses access immediately.
- Login is rate limited in Redis: `LOGIN_MAX_FAILURES` failed attempts per store and email, plus `LOGIN_IP_MAX_ATTEMPTS` attempts per IP, within each `LOGIN_WINDOW_SECONDS` window. The account failure cap is reserved atomically, so concurrent guesses cannot overshoot it. A successful login still clears the failure count. If Redis is down, login returns 503 rather than running without limits.
- `REFRESH_COOKIE_SECURE=false` is only for local http. Keep it `true` (the default) anywhere served over HTTPS.

Clear a local lockout:

```bash
docker compose exec -T redis sh -c 'redis-cli -n 0 --scan --pattern "rl:login:*" | xargs -r redis-cli -n 0 del'
```

See also the per-IP rate limit note in [Before deployment](deployment.md).
