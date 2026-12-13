---
type: how-to
---

# Reverse proxy + TLS

Put DuckHaven behind a reverse proxy that terminates TLS, for any deployment reachable beyond a private network.

The bundled `api` service publishes plain HTTP on port 8000. Caddy is the smallest path; nginx, Traefik and
Cloudflare Tunnel work as well.

## Before you begin

- **You need:** a DNS name pointing at the host, and shell access to the host to set `.env`.
- **Applies to:** the compose stack. For a deployment reached only over Tailscale or a VPN, see
  [Private-network deploys](#private-network-deploys).

## Caddy (recommended)

`Caddyfile`:

```caddy
duckhaven.example.com {
    encode gzip
    reverse_proxy api:8000
}
```

Add Caddy alongside the existing stack as a compose overlay
(`docker-compose.tls.yml`):

```yaml
services:
  caddy:
    image: caddy:2-alpine
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy_data:/data
      - caddy_config:/config
    depends_on:
      api:
        condition: service_healthy

  # Drop the direct port 8000 publish; only Caddy is exposed.
  api:
    ports: !reset []

volumes:
  caddy_data:
  caddy_config:
```

Launch with the overlay:

```bash
docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d
```

`!reset` needs Docker Compose 2.24 or later. A plain `ports: []` does not remove the port: Compose merges the two
files' lists, and the API stays published on 8000. Check that only Caddy publishes ports:

```bash
docker compose -f docker-compose.yml -f docker-compose.tls.yml config --format json \
  | jq -c '{api: .services.api.ports, caddy: [.services.caddy.ports[].published]}'
```

```json
{"api":null,"caddy":["80","443"]}
```

Set `COOKIE_SECURE=true` in `.env` so the api issues `Secure`-flagged session
cookies, which the browser then never sends over plain HTTP.

Caddy auto-provisions a Let's Encrypt cert for the hostname on first request.

## Nginx Proxy Manager

If you already run [Nginx Proxy Manager](https://nginxproxymanager.com/) for
other services, point it at DuckHaven instead of running Caddy. NPM gives
you a GUI for proxy hosts and Let's Encrypt; the trade-off vs Caddy is one
extra container and a few clicks per host.

### Put DuckHaven and NPM on a shared docker network

NPM can only reach the api container by name if both are on the same docker
network. Easiest pattern: create an external network and attach both stacks
to it.

```bash
docker network create proxy
```

In NPM's compose file, attach the `app` service to `proxy`:

```yaml
services:
  app:
    image: jc21/nginx-proxy-manager:latest
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
      - "81:81"   # admin UI
    volumes:
      - npm_data:/data
      - npm_letsencrypt:/etc/letsencrypt
    networks:
      - proxy

networks:
  proxy:
    external: true

volumes:
  npm_data:
  npm_letsencrypt:
```

Beside DuckHaven's compose file, add an overlay, `docker-compose.npm.yml`, that puts the api service on the same
external network and drops the direct port 8000 publish, so NPM is the only ingress:

```yaml
services:
  api:
    ports: !reset []
    networks:
      - default
      - proxy

networks:
  proxy:
    external: true
```

Start the stack with it, `docker compose -f docker-compose.yml -f docker-compose.npm.yml up -d`, and pass both files
to every later `docker compose` command.

### Create the proxy host in the NPM UI

1. Open NPM's admin UI on port 81 and sign in (default `admin@example.com`
   / `changeme`; change it on first login).
2. **Hosts → Proxy Hosts → Add Proxy Host**.
   - **Domain Names:** `duckhaven.example.com`
   - **Scheme:** `http`
   - **Forward Hostname / IP:** `api` (the compose service name)
   - **Forward Port:** `8000`
   - **Cache Assets:** off
   - **Block Common Exploits:** on
   - **Websockets Support:** **on** *(required: the agent
     `/agents/connect` endpoint is a WebSocket)*
3. **SSL** tab:
   - **SSL Certificate:** *Request a new SSL Certificate*
   - **Force SSL:** on
   - **HTTP/2 Support:** on
   - **Use a DNS Challenge:** only if your host isn't publicly reachable on
     port 80 (Let's Encrypt's HTTP-01 challenge needs that).
4. Save. NPM provisions the cert and reloads in a few seconds.

### Bump the WebSocket timeout

NPM inherits nginx's 60-second `proxy_read_timeout`, which closes idle
WebSocket connections, so agents reconnect every minute and fill the
audit log. Open the proxy host's **Advanced** tab and paste:

```nginx
proxy_read_timeout 86400s;
proxy_send_timeout 86400s;
```

24 hours is conventional for long-lived WebSockets; lower it if you prefer
shorter sessions.

### Set `COOKIE_SECURE=true`

Same as the Caddy path: NPM terminates TLS, so have the api issue
`Secure`-flagged cookies. Add to DuckHaven's `.env`:

```sh
COOKIE_SECURE=true
```

NPM forwards `X-Forwarded-Proto: https` and `X-Forwarded-Host: <your
hostname>` by default; both are what DuckHaven reads to derive the agent
`control_plane_url`, so the add-agent dialog will render `wss://...`
snippets correctly with no extra config.

## What the agent sees

`POST /api/admin/agents/bootstrap` reads `X-Forwarded-Proto` / `X-Forwarded-Host`
(set automatically by Caddy and most other proxies). The compose snippet
generated in the admin UI uses `wss://duckhaven.example.com/agents/connect`
when fronted by TLS, `ws://...` otherwise.

Agents that dial in through the proxy also need `TRUSTED_PROXY_INGRESS=true` in `.env`. The control plane fetches
query results from the address an agent connected from, and behind a proxy the connection comes from the proxy; the
setting makes the API take the agent's address from the `X-Forwarded-For` header that Caddy and NPM set. Set it only
while the proxy is the API's only ingress, as in both setups above: with port 8000 published, a client could name any
address in the header.

## Security headers

DuckHaven sets its own security headers, so the proxy needs to add none. Every response carries
`X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`. The web app's page also carries a
Content-Security-Policy that allows scripts, styles, images, fonts and requests from DuckHaven's own origin only:

```
default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:;
connect-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'
```

To see it through the proxy:

```sh
curl -sI https://duckhaven.example.com/ | grep -i content-security-policy
```

The browser refuses anything the proxy or a CDN injects into the page from another origin, such as an analytics
snippet or Cloudflare Rocket Loader, and `frame-ancestors 'none'` stops another site from showing DuckHaven in a frame.
If the proxy sends a Content-Security-Policy of its own, the browser applies both, and a resource loads only if each
policy allows it. To have only the proxy's policy apply, set `CSP_ENABLED=false` in `.env` and restart the API.

## Check that it worked

Open `https://duckhaven.example.com`, sign in, and stay signed in after a reload. In **Compute → Generate bootstrap**,
the snippet's `CONTROL_PLANE_URL` starts with `wss://`.

## If it goes wrong

- **Sign-in returns to the login page.** `COOKIE_SECURE` does not match how users reach DuckHaven; see [Troubleshoot
  sign-in and access](../access/troubleshooting.md#sign-in-seems-to-succeed-then-returns-to-the-login-page).
- **Agents behind the proxy disconnect, or never connect.** The proxy must pass WebSocket upgrades on
  `/agents/connect` and must not close idle connections quickly. Raise its read timeout.
- **The bootstrap snippet shows `ws://` or the wrong host.** The proxy does not send `X-Forwarded-Proto` and
  `X-Forwarded-Host`; configure it to.
- **Query results from an agent behind the proxy fail to load.** `TRUSTED_PROXY_INGRESS` is not `true`, so the
  control plane recorded the proxy's address for the agent. Set it, restart the API, then restart the agent so it
  reconnects; see [What the agent sees](#what-the-agent-sees).

- **The page is blank or partly missing, and the browser console says the page "violates the following Content
  Security Policy directive".** Something between the browser and DuckHaven added a script, style or font from another
  origin. Set `CSP_REPORT_ONLY=true` and restart the API: the page works, and the console lists each thing the policy
  would block. Then remove the injection, or set `CSP_ENABLED=false` and have the proxy send a policy that allows it;
  see [Security headers](#security-headers).

## Private-network deploys

For Tailscale / WireGuard / VPN-only deploys, you can skip TLS termination
entirely, since the tunnel encrypts the wire. Leave `COOKIE_SECURE=false` (the
default) and address the api by its private hostname.

## Related

- [Docker Compose](install.md): the install this proxy fronts.
- [Configuration](../reference/configuration.md): `COOKIE_SECURE`, `CSP_ENABLED` and the other settings named here.
- [Troubleshoot the deployment](../operations/troubleshooting.md): sign-in loops and unreachable hosts.
