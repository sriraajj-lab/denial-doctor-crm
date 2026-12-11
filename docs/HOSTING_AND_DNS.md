# Hosted Multi-Subdomain Deployment, DNS & SSL Guide

This CRM deploys **only** on dedicated subdomains so public marketing sites (`denialsdoctor.com` and `dharmasolutions.com`) stay completely untouched:

- **DenialsDoctor:** `https://crm.denialsdoctor.com`
- **Dharma Solutions:** `https://crm.dharmasolutions.com`

## 1. Exact DNS Records Needed (Do NOT change DNS without owner approval)

Create **only** these subdomain records at your DNS registrar / Cloudflare:

| Domain | Record Type | Host / Name | Value / Target | TTL | Proxy / Note |
| --- | --- | --- | --- | --- | --- |
| `denialsdoctor.com` | `A` (or `CNAME`) | `crm` | `<VPS_PUBLIC_IPV4>` | Auto / 300s | Points `crm.denialsdoctor.com` to VPS |
| `dharmasolutions.com` | `A` (or `CNAME`) | `crm` | `<VPS_PUBLIC_IPV4>` | Auto / 300s | Points `crm.dharmasolutions.com` to VPS |

Optional IPv6 (`AAAA`) records may be added for `crm` pointing to `<VPS_PUBLIC_IPV6>`. Do **not** alter `@` (apex), `www`, `MX`, `SPF`, or `DKIM` records for either domain.

## 2. Production Hosting Architecture

Defined in [docker-compose.yml](file:///c:/Users/sreer/Revenue/phase0/deploy/docker-compose.yml):

1. **Two isolated application containers** sharing one hardened Docker image ([Dockerfile](file:///c:/Users/sreer/Revenue/phase0/deploy/Dockerfile)):
   - `crm-denialsdoctor` pinned server-side with `FIXED_TENANT_ID=denialsdoctor`, `STRICT_HOST_ROUTING=true`, `FORCE_HTTPS_COOKIES=true`.
   - `crm-dharmasolutions` pinned server-side with `FIXED_TENANT_ID=dharmasolutions`, `STRICT_HOST_ROUTING=true`, `FORCE_HTTPS_COOKIES=true`.
   *(Alternative single-container host-routed mode for combined owner reporting across both profiles runs with `FIXED_TENANT_ID=` unset and `STRICT_HOST_ROUTING=true` on a shared PostgreSQL instance with strict row-level `tenant_id` separation.)*
2. **Separate PostgreSQL 17 databases/volumes:** `crm-pg-denialsdoctor` and `crm-pg-dharmasolutions`.
3. **Separate file storage & log volumes:** `/app/data/profiles/denialsdoctor` vs `/app/data/profiles/dharmasolutions`.
4. **HTTPS-only reverse proxy:** [Caddyfile](file:///c:/Users/sreer/Revenue/phase0/deploy/Caddyfile) (or [nginx.conf.example](file:///c:/Users/sreer/Revenue/phase0/deploy/nginx.conf.example)).

## 3. SSL Setup Instructions (Caddy Automatic HTTPS)

1. Provision a Linux VPS (Ubuntu 24.04 LTS, 2 vCPU / 4 GB RAM minimum) and open firewall ports **80/tcp**, **443/tcp**, and **22/tcp** (UFW):
   ```bash
   ufw allow 22/tcp && ufw allow 80/tcp && ufw allow 443/tcp && ufw enable
   ```
2. Approve and publish the two `crm` DNS `A` records pointing to the VPS IP.
3. Verify DNS propagation (`dig +short crm.denialsdoctor.com` and `dig +short crm.dharmasolutions.com`).
4. Set `ADMIN_EMAIL`, `DD_POSTGRES_PASSWORD`, and `DS_POSTGRES_PASSWORD` in `.env` (plus `DD_MODEL_API_KEY` etc.).
5. Launch the stack from `phase0/`:
   ```bash
   docker compose -f deploy/docker-compose.yml --env-file .env up -d --build
   ```
6. Caddy automatically obtains Let's Encrypt TLS certificates for both `crm.denialsdoctor.com` and `crm.dharmasolutions.com` and enforces HTTPS redirects + HSTS headers.
7. Open `https://crm.denialsdoctor.com` and `https://crm.dharmasolutions.com` to run the one-time **Create first owner account** screen (12+ character strong password) on each instance.

## 4. Automated Daily Backups & Restore Test

Schedule [backup_profiles.sh](file:///c:/Users/sreer/Revenue/phase0/deploy/backup_profiles.sh) via `crontab -e`:
```cron
30 2 * * * BACKUP_ROOT=/opt/crm-backups /opt/sales-crm/phase0/deploy/backup_profiles.sh >> /var/log/crm_backup.log 2>&1
```
Each nightly run dumps separate `pg_dump` custom-format archives and separate `tar.gz` document archives for `denialsdoctor` and `dharmasolutions` with 30-day pruning.
