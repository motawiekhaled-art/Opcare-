# The API

Everything the web pages do goes through the same HTTP API, so integrations can do it too.

## Authentication

1. `POST /api/login` with `{"username", "password"}` returns a token.
2. Send it in every request as `Authorization: Bearer <token>`. API routes do not accept tokens in addresses; the one
   exception is the live stream, which scripts may still open with `?token=` (prefer a ticket, below).
3. For machines and scripts, the installation can hold static tokens (`OPCARE_API_TOKENS_FILE`, a JSON file of
   `{"<token>": {"user", "role"}}`). Give each integration its own token and the smallest role it needs.

The live stream (`/api/live`) is a Server-Sent-Events stream; ask for a one-use 30-second ticket with
`POST /api/live/ticket` first.

## Conventions

- JSON in and out, UTF-8; times in UTC (RFC 3339) or epoch milliseconds where named `_ms`.
- Errors: `{"error": {"code": "...", "message": "..."}}` with the usual HTTP status codes (400, 401, 403, 404, 409,
  413, 429).
- A customer's people get only their own sites' data from every route marked below; other routes are refused to
  them.

## Routes

This table is made from the product's own routes.

{{api}}
