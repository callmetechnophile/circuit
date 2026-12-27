# Permanent HTTPS Endpoint Setup (Tailscale Funnel & Cloudflare)

CIRCUIT exposes **only** the OAuth 2.1 `/mcp`-only gateway (`apps/api/oauth_gateway.py` on `127.0.0.1:8050`) to remote web agents (Claude Web, Gemini Web, generic remote MCP clients).  
SurrealDB (`127.0.0.1:8010`), Redis (`127.0.0.1:6379`), and internal routes (`/api/v1/*`, `/docs`, `/connections`) stay strictly loopback-only (`404` publicly).

Quick Tunnels (`trycloudflare.com`) rotate hostnames on every restart. Use one of the two permanent options below.

---

## Option 1 — Tailscale Funnel *(Recommended: Free, No Domain Required)*

Gives you a permanent TLS endpoint like `https://<device>.<tailnet>.ts.net/mcp` that survives restarts and IP changes.

### 1. Install & sign in to Tailscale
Install [Tailscale](https://tailscale.com/download) on the machine running CIRCUIT and sign in.

Check your permanent DNS name:
```powershell
tailscale status --json
# Look at Self.DNSName (e.g. my-pc.tail12345.ts.net)
```

### 2. Enable Funnel for `127.0.0.1:8050`
```powershell
tailscale funnel --bg http://127.0.0.1:8050
```
If Funnel is not enabled on your tailnet yet, Tailscale prints a one-click approval URL (`https://login.tailscale.com/f/funnel?node=...`). Open it and click **Enable**.

Verify status:
```powershell
tailscale funnel status
```
To disable later:
```powershell
tailscale funnel --https=443 off
```

### 3. Wire CIRCUIT to your permanent URL
```powershell
$BASE = 'https://<device>.<tailnet>.ts.net'

# Terminal 1: CIRCUIT API (loopback 127.0.0.1:8000)
$env:ECB_PUBLIC_MCP_BASE_URL = $BASE
$env:ECB_REDIS_ENABLED = 'true'
$env:ECB_REDIS_URL = 'redis://127.0.0.1:6379/0'
python -m apps.api.main

# Terminal 2: OAuth 2.1 /mcp-only gateway (loopback 127.0.0.1:8050)
python -m apps.api.oauth_gateway `
  --host 127.0.0.1 --port 8050 `
  --upstream http://127.0.0.1:8000 `
  --public-base-url $BASE
```

### 4. Verify security & connectivity
```powershell
# Should return 200 {"status":"ok"}
Invoke-WebRequest "$BASE/health" -UseBasicParsing

# Should return 200 with issuer/resource matching $BASE
Invoke-WebRequest "$BASE/.well-known/oauth-protected-resource/mcp" -UseBasicParsing
Invoke-WebRequest "$BASE/.well-known/oauth-authorization-server" -UseBasicParsing

# Should return 401 with WWW-Authenticate
# Should return 404 on /api/v1/projects and /docs
```

Then register **`https://<device>.<tailnet>.ts.net/mcp`** once in Claude Web / Gemini Web (OAuth).

---

## Option 2 — Cloudflare Named Tunnel *(Free with Your Own Domain)*

Best if you already own a domain managed on Cloudflare DNS.

```powershell
$cf = 'cloudflared' # or full path to cloudflared.exe
& $cf tunnel login
& $cf tunnel create circuit
& $cf tunnel route dns circuit circuit.yourdomain.com
```

Create `~/.cloudflared/config.yml`:
```yaml
tunnel: <TUNNEL-UUID>
credentials-file: <PATH-TO>/<TUNNEL-UUID>.json
ingress:
  - hostname: circuit.yourdomain.com
    service: http://127.0.0.1:8050
  - service: http_status:404
```

Validate and run:
```powershell
& $cf tunnel ingress validate
& $cf tunnel run circuit
```
Then set `$BASE = 'https://circuit.yourdomain.com'` and start `apps.api.main` + `apps.api.oauth_gateway` exactly as in Step 3 above.

> **Note:** `*.github.io` and `*.vercel.app` subdomains cannot be used for Cloudflare Named Tunnels because Cloudflare requires DNS zone control. Use **Tailscale Funnel** if you don't own a custom domain.
