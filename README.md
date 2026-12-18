# kitchenowl-mcp

An [MCP](https://modelcontextprotocol.io) server for [KitchenOwl](https://github.com/TomBursch/kitchenowl), built with [FastMCP](https://gofastmcp.com). It lets AI assistants (Claude, or any MCP client) manage your shopping lists, recipes, meal plan, and shared expenses over KitchenOwl's REST API.

It runs as a standalone service with streamable HTTP transport — typically as a Docker container next to your KitchenOwl instance. It is independent of KitchenOwl's built-in `/api/mcp` endpoint and also works with older KitchenOwl servers.

## Quick start (Docker Compose)

```bash
cp .env.example .env      # fill in KITCHENOWL_TOKEN (and JWT_SECRET_KEY for the bundled KitchenOwl)
docker compose up -d
```

The MCP endpoint is then available at `http://localhost:8000/mcp`.

If you already run KitchenOwl elsewhere, only build/run the `kitchenowl-mcp` service and point `KITCHENOWL_URL` at your instance.

### Configuration

| Env var | Required | Default | Description |
|---|---|---|---|
| `KITCHENOWL_URL` | yes | — | Base URL of your KitchenOwl instance (no trailing `/api`) |
| `KITCHENOWL_TOKEN` | yes, unless `MCP_BASE_URL` | — | Long-lived token of the KitchenOwl user to act as |
| `KITCHENOWL_TOKEN_FILE` | no | unset | Read `KITCHENOWL_TOKEN` from this file instead (see [Running sandboxed](#running-sandboxed)) |
| `KITCHENOWL_HOUSEHOLD_ID` | no | auto | Default household; auto-picked when the user has exactly one |
| `MCP_HOST` / `MCP_PORT` / `MCP_PATH` | no | `0.0.0.0` / `8000` / `/mcp` | Where the MCP HTTP endpoint listens |
| `MCP_SERVER_TOKEN` | no | unset | If set, MCP clients must send `Authorization: Bearer <token>` |
| `MCP_BASE_URL` | no | unset | Public URL of this server; enables OAuth, where each user logs in with their own KitchenOwl account |
| `MCP_SECRET_KEY` | with `MCP_BASE_URL` | — | Key that encrypts OAuth client ids, codes and tokens |
| `MCP_SECRET_KEY_FILE` | no | unset | Read `MCP_SECRET_KEY` from this file instead |
| `MCP_DATA_DIR` | no | unset | Legacy only: folder with the `clients.json` that versions before stateless registration wrote; read once at startup so those clients keep working, never written |
| `MCP_ALLOWED_REDIRECT_URIS` | no | claude.ai and claude.com callbacks | Comma-separated redirect URIs (exact match) that OAuth clients may register; others get `invalid_redirect_uri` |
| `KITCHENOWL_UDS` | no | unset | Reach KitchenOwl through this unix socket; TLS still goes end to end to the `KITCHENOWL_URL` host |
| `MCP_UDS` | no | unset | Listen on a unix socket at this path instead of `MCP_HOST`/`MCP_PORT`, for sandboxes that cannot pass systemd's socket (e.g. gVisor); the socket is world-connectable, so its directory decides who reaches it |

### Getting a long-lived token

In the KitchenOwl app: **Profile → Sessions → create a long-lived token**, or via the API:

```bash
# 1. Log in (returns a short-lived access_token)
curl -X POST "$KITCHENOWL_URL/api/auth" -H 'Content-Type: application/json' \
     -d '{"username":"you","password":"your-password"}'

# 2. Mint a long-lived token with it
curl -X POST "$KITCHENOWL_URL/api/auth/llt" \
     -H "Authorization: Bearer <access_token>" \
     -H 'Content-Type: application/json' -d '{"device":"kitchenowl-mcp"}'
```

## Connecting a client

- **Claude Code**: `claude mcp add --transport http kitchenowl http://localhost:8000/mcp`
- **Claude Desktop / claude.ai custom connector**: add a remote MCP server with the URL `https://<your-host>/mcp` (must be HTTPS-reachable; put a reverse proxy in front)
- **MCP Inspector**: `npx @modelcontextprotocol/inspector`, connect to `http://localhost:8000/mcp` (streamable HTTP)

If `MCP_SERVER_TOKEN` is set, configure the client to send it as a bearer token.

## Tools

All household-scoped tools take an optional `household_id`; with a single household (or `KITCHENOWL_HOUSEHOLD_ID` set) it can be omitted.

**Households** — `list_households`, `get_household` (includes member ids for expenses)

**Shopping lists** — `list_shopping_lists`, `create_shopping_list`, `rename_shopping_list`, `delete_shopping_list`, `get_shopping_list_items`, `add_shopping_list_item`, `update_shopping_list_item`, `remove_shopping_list_items` (batch), `get_recent_items`, `get_suggested_items`, `add_recipe_items_to_shopping_list`, `search_items`, `update_item`

> KitchenOwl has no check/uncheck state: **removing an item means it was purchased** and feeds the purchase history and suggestions.

**Recipes** — `list_recipes`, `search_recipes`, `get_recipe`, `create_recipe`, `update_recipe`, `delete_recipe`, `import_recipe_from_url` (scrapes a recipe website; returns a draft unless `save=true`)

**Meal planner** — `get_meal_plan`, `add_recipe_to_plan`, `remove_recipe_from_plan`, `get_recipe_suggestions`

**Expenses** — `list_expenses`, `add_expense`, `update_expense`, `delete_expense`, `get_expense_categories`, `create_expense_category`, `get_expense_overview`

## Security

By default the MCP endpoint is **unauthenticated** — anyone who can reach it acts as the configured KitchenOwl user. Options, in increasing order of robustness:

1. Keep the port on a trusted network (Docker-internal, LAN, VPN).
2. Set `MCP_SERVER_TOKEN` to require a bearer token (static token — fine for personal use, not a full auth system).
3. Put a reverse proxy (Caddy/Traefik/nginx) with TLS in front — required anyway for claude.ai remote connectors.

### OAuth redirect URIs

In OAuth mode an authorization code carries the user's KitchenOwl token, so codes are only sent
to known callbacks. By default these are claude.ai's connector callbacks
(`https://claude.ai/api/mcp/auth_callback`, `https://claude.com/api/mcp/auth_callback`). To use
another OAuth client (e.g. MCP Inspector), list every URI it needs in `MCP_ALLOWED_REDIRECT_URIS`.
Registrations whose URIs are no longer allowed stop working.

Client registration is stateless: `/register` seals the client's redirect URIs, auth method,
secret and a name cut to 100 characters into the `client_id` it returns (encrypted with
`MCP_SECRET_KEY`), and drops the other metadata. The server writes nothing to disk, so an
unauthenticated client cannot fill it. Changing `MCP_SECRET_KEY` invalidates every client id,
code and token; clients then register again.

## Running sandboxed

The server can run without any network access of its own, e.g. under systemd with
`PrivateNetwork=yes` and `RestrictAddressFamilies=AF_UNIX`. All of this is opt-in; without these
settings it binds `MCP_HOST`/`MCP_PORT` and connects to KitchenOwl directly. It needs no
writable path: codes, tokens and client registrations all live in encrypted blobs.

- Ingress: with socket activation (`LISTEN_PID` is this process, `LISTEN_FDS` >= 1) it serves on
  the inherited fd 3 instead of binding a port. Point the reverse proxy at the `.socket` unit's
  path.
- Egress: set `KITCHENOWL_UDS` to a unix socket whose other end is a plain TCP forwarder to the
  KitchenOwl host, e.g. `systemd-socket-proxyd kitchenowl.example.com:443`. The URL stays
  `https://kitchenowl.example.com`, so SNI and certificate checks still target that host and the
  forwarder only sees ciphertext.
- Secrets: `MCP_SECRET_KEY_FILE` / `KITCHENOWL_TOKEN_FILE` read the value from a file
  (surrounding whitespace stripped). A relative path resolves against `$CREDENTIALS_DIRECTORY`,
  so with `LoadCredential=mcp-secret-key:/path/on/host` you set `MCP_SECRET_KEY_FILE=mcp-secret-key`.
- Host header: requests with the proxy's public `Host` (e.g. `kitchenowl-mcp.example.com`) are
  accepted; FastMCP's Host/Origin check is off unless you enable it with
  `FASTMCP_HTTP_HOST_ORIGIN_PROTECTION`, which then reads `FASTMCP_HTTP_ALLOWED_HOSTS`.

```ini
# kitchenowl-mcp.socket
[Socket]
ListenStream=/run/kitchenowl-mcp/http.sock

# kitchenowl-mcp.service
[Service]
ExecStart=/path/to/kitchenowl-mcp
Environment=KITCHENOWL_URL=https://kitchenowl.example.com
Environment=MCP_BASE_URL=https://kitchenowl-mcp.example.com
Environment=MCP_SECRET_KEY_FILE=mcp-secret-key
Environment=KITCHENOWL_UDS=/run/kitchenowl-egress/egress.sock
LoadCredential=mcp-secret-key:/etc/kitchenowl-mcp/secret-key
PrivateNetwork=yes
RestrictAddressFamilies=AF_UNIX
```

## Development

```bash
uv sync                                   # install deps (Python >= 3.11)
uv run pytest                             # run the test suite (mocked KitchenOwl API)
uv run ruff check .                       # lint
KITCHENOWL_URL=... KITCHENOWL_TOKEN=... uv run kitchenowl-mcp   # run locally
```

The tests use FastMCP's in-memory client with a [respx](https://lundberg.github.io/respx/)-mocked KitchenOwl API, so no running KitchenOwl instance is needed.

## Limitations / roadmap

- No item-catalog create/delete tools (`add_shopping_list_item` creates catalog items implicitly).
- No household create/delete or member management.
- Recipe `update_recipe` with `items`/`tags` replaces the full list (KitchenOwl API semantics).
- KitchenOwl's own experimental MCP endpoint (`/api/mcp`, recent versions) is an alternative if you don't need a separately deployable server.
