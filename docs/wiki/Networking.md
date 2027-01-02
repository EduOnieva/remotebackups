# Networking

Three questions decide the setup: how the container reaches the destination, who can reach
the UI, and whether a reverse proxy sits in front of it.

## Reaching the destination

- **LAN.** The plain compose file with the destination's LAN address or name in
  `REMOTE_HOST`.
- **Host already on the tailnet or a VPN.** The plain compose file; the container reaches
  whatever the host can reach, so `REMOTE_HOST` can be a MagicDNS name or a tailnet IP.
- **Tailscale sidecar.** When the server itself is not on the tailnet, or you want the UI
  reachable only from the tailnet, `docker-compose.tailscale.yaml` runs the official
  `tailscale/tailscale` container and puts remotebackups in its network namespace.

## The Tailscale sidecar

```yaml
services:
  tailscale:
    image: tailscale/tailscale:stable
    hostname: remotebackups            # the node name on the tailnet
    environment:
      - TS_AUTHKEY=tskey-auth-...
      - TS_STATE_DIR=/var/lib/tailscale
      - TS_USERSPACE=false
      - TS_AUTH_ONCE=true
      - TS_ENABLE_HEALTH_CHECK=true
      - TS_LOCAL_ADDR_PORT=127.0.0.1:9002
    volumes:
      - ./config/tailscale:/var/lib/tailscale
    devices:
      - /dev/net/tun:/dev/net/tun
    cap_add:
      - net_admin
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://127.0.0.1:9002/healthz"]
  remotebackups:
    network_mode: service:tailscale
    depends_on:
      tailscale:
        condition: service_healthy
```

- **Auth key.** Create it at https://login.tailscale.com/admin/settings/keys. A reusable,
  pre-authorised key avoids a visit to the admin console at the first start. With
  `TS_AUTH_ONCE=true` the identity in the state volume is reused on every restart, so the key
  is needed once; it can expire afterwards.
- **Kernel networking.** `TS_USERSPACE=false` with `/dev/net/tun` and `net_admin` gives the
  sidecar real networking; the userspace mode works without them but is slower and cannot be
  reached as a plain IP by everything.
- **The UI** is at `http://<node-name>:8080` from any device on the tailnet. Nothing is
  published on the LAN unless you uncomment `ports:` on the *tailscale* service, since that
  is the container that owns the network namespace.
- **Health.** remotebackups waits for the sidecar's health check, so a run cannot start
  before the tailnet is up.
- **HTTPS.** Tailscale Serve terminates TLS with a certificate for your tailnet name:
  `docker exec remotebackups-tailscale tailscale serve --bg 8080`, then the UI is at
  `https://<node-name>.<tailnet>.ts.net`. Serve passes the original `Host`, so the UI needs
  nothing else.

## Who can reach the UI

The UI keeps no accounts of its own. It starts and stops backups, deletes history and shows
your paths, so it belongs where only you can reach it: on the tailnet, on the LAN, or behind
a reverse proxy. Do not publish port 8080 on a public address. Three optional locks go on
top: `WEB_TOKEN`, a sign-in with your own OpenID Connect provider, or both, and beside
either of them a read-only token for dashboards. With none set, the page is open to whoever
reaches it.

`WEB_TOKEN` is a second lock, not a reason to publish the port. When it is set, everything
wants the token except `/healthz` (Docker's own check), the page's static files and the
login page:

- **The page** sends you to a login that asks for the token once and sets a cookie for the
  browser session. The cookie holds a keyed hash of the token, is `HttpOnly` and
  `SameSite=Strict`, and is `Secure` when the page is reached over HTTPS, as through a proxy
  that sets `X-Forwarded-Proto`.
- **Scripts and dashboards** send `Authorization: Bearer <token>`.
- **Choosing it:** 16 characters or more, for example `openssl rand -hex 24`, passed as
  `FILE__WEB_TOKEN` so it is not in `docker inspect`. Changing it logs every browser out.

With `WEB_EDIT_CONFIG=true` the page can also change `config.yaml` ([[Configuration]]), and
then a login is worth much more: whoever holds it can point a folder entry at any path the
container can read, and with `mirror: true` can replace what a destination folder holds.
It is off unless switched on, and refused without a login unless
`WEB_EDIT_WITHOUT_LOGIN=true` is set too. The destination, its keys and
the webhook live in the environment, which the page cannot change, and `ALLOW_DELETE=false`,
also there, stops every deletion the tool itself would make.

Those are guards against mistakes, not against a person who holds that login and means
harm. The rsync options are among what the page changes, and an option can do what no
setting should: `--files-from=` with the key's path makes a dry run print the key's lines
into the run's log, and `--rsync-path=` runs a command on the destination. So count a login
that may edit as a shell in the container, and give it only to people who could have that.
A destination key limited with `rrsync` ([[Destinations]]) still holds against the second.

**Editing without a login takes two switches, on purpose.** `WEB_EDIT_CONFIG=true` alone does
not start without a login. `WEB_EDIT_WITHOUT_LOGIN=true` is an explicit safety check: with it
you say that you know the page has no login and want it to edit all the same. So nobody gets
there by accident, for example when the line of the token goes missing.

It gives that shell to every device and every container that
reaches the page. Use it only where nothing but your own devices does, as on a tailnet. And
your own browser is a way in too: a hostile web site can point its own name at your page's
address (DNS rebinding) and then speak to the page as if it were part of it. So reach the
page through a proxy that answers to its own host name only, and do not publish the
container's port beside it. The container logs a warning at every start while this is on.

## Signing in with an OpenID Connect provider

With a provider such as Authentik set, a person who opens the page is sent to the provider,
signs in there and comes back. No proxy lines and no extra container: the tool does it.

```yaml
    environment:
      - OIDC_ISSUER=https://auth.example.net/application/o/remotebackups/
      - OIDC_CLIENT_ID=remotebackups
      - FILE__OIDC_CLIENT_SECRET=/run/secrets/oidc_client_secret
      - WEB_PUBLIC_URL=https://backups.example.net
      - FILE__WEB_TOKEN=/run/secrets/web_token             # optional: the way in when the provider is down
      - FILE__WEB_READ_TOKEN=/run/secrets/web_read_token   # optional: for a dashboard card
    volumes:
      - /srv/secrets/remotebackups:/run/secrets:ro         # or Compose's own secrets:
```

The four first lines go together; with only some of them the container does not start and
says which is missing. `OIDC_SESSION_HOURS` (12), `OIDC_GROUP` and `WEB_SESSION_SECRET` are
optional; [[Configuration]] describes each.

- **`WEB_PUBLIC_URL` is the address in your browser,** not what the container sees. Behind
  a proxy that ends HTTPS the tool is called with plain HTTP, so the way back from the
  provider, `<WEB_PUBLIC_URL>/login/callback`, and the `Secure` flag of the cookie are taken
  from this setting alone.
- **The checks** of a sign-in are done by the Authlib library, not by code of this project:
  state, nonce, PKCE (S256), and the ID token's signature, issuer, audience and expiry.
- **The session** lives in your browser, as a signed cookie: `HttpOnly`, `SameSite=Lax`, and
  `Secure` over HTTPS. It holds your name and when the login ends, never a token of the
  provider. Nothing is written to disk or kept in memory, so a read-only container needs
  nothing more. A login lasts `OIDC_SESSION_HOURS`, counted from the sign-in.
- **At a restart** everyone is signed out, because the key that signs the cookie is made at
  each start; the next visit goes through the provider, usually without a password. Set
  `WEB_SESSION_SECRET` (as `FILE__WEB_SESSION_SECRET`, `openssl rand -hex 32`) to keep logins
  across restarts.
- **When the provider is down,** open `<page>/login`: it has the token field beside the
  **Sign in** button, so `WEB_TOKEN` is the way in. You also land there, with the reason,
  when a sign-in fails. Without `WEB_TOKEN` there is no way in until the provider is back;
  backups go on regardless, since the provider is asked only when somebody signs in.
- **Sign out** in the page's header ends the login in this tool. The provider's own session
  stays, so **Sign in** lets you back in without a password.
- **Who was in:** the container log has one line for each sign-in and each refusal, such as
  `Sign-in: user=alex via=provider` and `Sign-in refused: via=provider user=alex reason=not a
  member of group backup-admins`. A token names nobody, so its first use after a start is
  logged instead (`In use since this start: via=read token`), and so is every refusal.
- **After a change on the provider's side** (another signing key, other addresses), restart
  the container: it reads the provider's discovery document once per start.

### Authentik

Tried with Authentik 2026.11.1 on 22 December 2026. One application and one provider per
instance of this tool:

1. *Applications → Providers → Create*, type **OAuth2/OpenID Provider**.
   - **Client type:** Confidential. Copy the **Client ID** and the **Client Secret**.
   - **Redirect URIs:** one entry, matching mode *Strict*:
     `https://backups.example.net/login/callback`.
   - **Signing Key:** select a certificate, such as *authentik Self-signed Certificate*.
     Without one Authentik signs with the client secret (HS256), and the tool refuses the
     sign-in and says so.
   - **Grant types:** *Authorization Code* must be among them. A provider created through
     Authentik's API has none, and every sign-in then ends with `invalid_request`.
   - **Scopes** (under *Advanced protocol settings*): `openid`, `profile` and `email`; the
     user's groups come in `profile`. Leave **Include claims in id_token** on and **Issuer
     mode** at "Each provider has a different issuer".
2. *Applications → Applications → Create*, pick that provider. The application's **slug** is
   part of the issuer: `OIDC_ISSUER=https://<authentik>/application/o/<slug>/`, with the
   slash at the end, exactly as `<that address>.well-known/openid-configuration` shows it
   under `issuer`.
3. **Who may enter:** bind a group to the application (its *Policy / Group / User Bindings*
   tab). A person outside it gets Authentik's own "Access denied" page and never comes back
   to the tool. That is one place to manage it; `OIDC_GROUP` does the same on the tool's
   side and is not needed then.

Authentik builds its addresses from the request it sees, so it must know its public address
(its *Base URL* setting, required since 2026.11) and trust the proxy in front of it
(`AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS`, since 2026.8). The container of this tool must
reach `OIDC_ISSUER` itself, by that same address: it fetches the discovery document, the
keys and the token from there.

### A read-only token for dashboards

`WEB_READ_TOKEN` opens two calls, `GET /api/status` and `GET /api/pool_status`, to whoever
sends it as `Authorization: Bearer <token>`. It cannot start or stop a run, delete or change
anything, and it reads neither the logs nor the configuration, which name your files and
folders; every other call answers 403. It works beside `WEB_TOKEN` or the sign-in, must
differ from `WEB_TOKEN`, and is 16 characters or more. [[API]] has the Homepage example.

The locks also block a trick the origin check below cannot: a hostile page that makes its
own domain name point to your server's address and talks to the UI as "the same origin".

What the UI does enforce: every state-changing call (`POST`, `PUT`, `DELETE`) must carry
`Content-Type: application/json` and come from the page's own origin, checked through the
browser's `Sec-Fetch-Site` and `Origin` headers. A page on another site cannot start, stop
or clear anything through your browser. Scripts add the header and are not browsers, so they
pass:

```bash
curl -X POST -H 'Content-Type: application/json' http://remotebackups:8080/api/runs -d '{"dry_run": true}'
```

The UI listens on every address of its network namespace. With a published port that is
what you want: Docker's `ports:` decides who reaches it. Without a `ports:` line, every
address of the namespace answers. With the Tailscale sidecar those are its tailnet address
and its address on the Docker network, which the host and other containers on that network
reach; with `network_mode: host` they are the host's own, the LAN's included. `WEB_HOST`
narrows that to one address: the sidecar's tailnet IP, a host's LAN address, or `127.0.0.1`
when only a reverse proxy on the same host should reach it. It must be an address the container has when it starts, or it stops with
"is ... not an address of this container?".

## Reverse proxies

The origin check compares the browser's `Origin` with the `Host` header the application
receives, or with `X-Forwarded-Host` when the proxy sets it. Caddy, Traefik and nginx with
the usual configuration pass the original `Host` and need nothing. A proxy that rewrites
`Host` to the upstream name must add `X-Forwarded-Host`, or every button answers "cross-site
request refused".

The live log is a Server-Sent Events stream. The application sends `X-Accel-Buffering: no`
and `Cache-Control: no-cache`, which nginx and most proxies honour, so the stream is not
buffered. If a proxy still shows the log only when the run ends, turn buffering off for that
location.

**Caddy**, with basic authentication:

```
backups.example.net {
    basic_auth {
        you $2a$14$...    # caddy hash-password
    }
    reverse_proxy remotebackups:8080
}
```

**Traefik** (labels on the remotebackups service):

```yaml
    labels:
      - traefik.enable=true
      - traefik.http.routers.remotebackups.rule=Host(`backups.example.net`)
      - traefik.http.routers.remotebackups.entrypoints=websecure
      - traefik.http.routers.remotebackups.tls.certresolver=letsencrypt
      - traefik.http.routers.remotebackups.middlewares=auth
      - traefik.http.middlewares.auth.basicauth.users=you:$$apr1$$...
      - traefik.http.services.remotebackups.loadbalancer.server.port=8080
```

**nginx**:

```nginx
location / {
    auth_basic           "backups";
    auth_basic_user_file /etc/nginx/htpasswd;
    proxy_pass           http://remotebackups:8080;
    proxy_http_version   1.1;
    proxy_set_header     Host $host;
    proxy_set_header     X-Forwarded-Host $host;
    proxy_set_header     X-Forwarded-Proto $scheme;
    proxy_read_timeout   1h;    # the log stream stays open for the whole run
}
```

With the Tailscale sidecar, point the proxy at the sidecar's node name, since that is where
port 8080 answers.

## Ports and the healthcheck

The web UI listens on 8080 inside the container; `WEB_PORT` changes that when something
else in the same network namespace already uses it. The Docker `HEALTHCHECK` asks `/healthz`
on that port with busybox `wget`, on loopback or on the address `WEB_HOST` names, so it
follows both on its own and ignores any proxy variable; `remotebackups healthcheck` asks
the same by hand. `/healthz` answers 503 when the scheduler loop has died, or when the
copies have stopped: a scheduled run that did not end well in time ([[Operations]] has the
rule). A destination that does not answer right now is shown in the UI and is not a health
failure, because a sleeping NAS is normal.
