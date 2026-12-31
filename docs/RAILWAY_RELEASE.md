# Railway release

Use a dedicated synthetic demo on Railway's recurring Free plan. Confirm the
workspace plan, usage, billing and hard stop before creating services. Keep
live AI disabled until the Cloudflare and Groq accounts and free quotas have
been verified separately. Check workspace billing again after the smoke test.

## Automated setup

The Railway definition in `.railway/railway.ts` provisions the private
PostgreSQL service and its volume, generates credentials on Railway, and
wires the Web service to a restricted database login. PostgreSQL applies
migrations before opening its network listener. On the initial import it
seeds the synthetic demo, prepares policy evidence and creates the
`railway-demo-admin` workspace account. Later starts preserve the data.
The Web service includes Railway's public domain in its host and CSRF
settings.

From a Railway CLI session linked to the verified Free project, run:

```sh
npm ci
railway config plan
railway config apply
railway domain --service agentic-rag-sql-analyst --port 8000
```

Use the domain command if the Web service has no public domain yet. Read
the generated demo password privately from `ANALYST_DEMO_PASSWORD` in the
**analyst-postgres** service variables. The Django runtime receives its own
secret and least-privilege database credentials.

For an existing service that already has a `SECRET_KEY`, set the local CLI
environment flag `ANALYST_RAILWAY_PRESERVE_SECRET_KEY=true` for both Plan and
Apply. Apply only a plan that preserves existing services, data and
secrets. If the legacy Config File path is still configured on the Web
service, use Railway's Config as Code cutover before applying the plan.
The linked service can use its existing domain. See [Railway Infrastructure
as Code](https://docs.railway.com/infrastructure-as-code).

## Manually managed services

- Web builds the root Dockerfile from the project's GitHub repository. Run
  one Gunicorn worker and two threads. Railway sets `PORT` and probes
  `/ready/`. Give Web the only public domain.
- PostgreSQL uses `pgvector/pgvector:0.8.2-pg17-bookworm` with its volume
  mounted at `/var/lib/postgresql/data`. Keep it on private networking.
  Configure the image's `POSTGRES_DB`, `POSTGRES_USER`, and
  `POSTGRES_PASSWORD` in Railway variables. The image needs a listener for
  the environment's private network. Enable Railway serverless for both
  services and verify database wake-up before sharing the demo.

Set the Web service's `SECRET_KEY` as a generated secret and `DATABASE_URL`
as the restricted Web login on the private PostgreSQL hostname.
Set `ALLOWED_HOSTS` to the generated hostname and `healthcheck.railway.app`.
Set `CSRF_TRUSTED_ORIGINS` to the exact HTTPS origin. Set
`AI_ENABLED=false` and `AI_FAKE_ENABLED=false` for the reviewed demo.
If exploratory SQL is enabled later, set `ANALYTICS_DATABASE_URLS` to the
JSON mapping from actual workspace IDs to their individual reader URLs.
The web process needs neither the bootstrap nor the migration credential.

## Fix a missing SECRET_KEY

If the deployment log says `Set SECRET_KEY in the environment or .env.`,
Gunicorn reached startup and Django could not load its production settings.
In **Railway → Web → Variables**, set `SECRET_KEY` to a stable random value
and seal it. Generate the value privately with the following command.

```sh
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

Check the Web service and environment that failed. Set the database and host
variables listed above, then deploy the staged changes. The Docker build uses
a temporary key to collect static files. The running container gets its own
key from Railway. Keep that runtime key across redeployments.

## Enable Cloudflare Workers AI

After confirming the Cloudflare Workers Free plan and the account's actual
limits, add the scoped Workers AI API token as a sealed
`CLOUDFLARE_API_TOKEN` in Web Variables. Set `CLOUDFLARE_ACCOUNT_ID` to the
account ID. To produce the verification JSON, set those same two variables
locally in the ignored `.env` file or in your shell. Run the following from
the project directory, using the UTC date you actually checked the account.

```sh
python manage.py cloudflare_verification --verified-on YYYY-MM-DD
```

Paste the printed JSON into `AI_FREE_VERIFICATION_JSON` in Web Variables.
It includes a digest to bind the verification to the configured token.
The same JSON schema can be supplied via `AI_FREE_VERIFICATION_FILE`.
When the inline variable is present, the app uses it as the verification
source. To continue using an existing secondary provider, include its
verified entry in the same JSON. Refresh the verification within seven UTC
days and after token rotation or a plan change.

Set `AI_ENABLED=true` and `AI_FAKE_ENABLED=false` and deploy the variable
changes. Check **Settings → Free AI availability** as a workspace admin.
The scoped reader and reviewed catalog still apply to exploratory queries.

## First database release for manually managed services

Run the following using the same image in an operator context that can reach
the private PostgreSQL service. Supply bootstrap and migration URLs to that
context only. Use a new synthetic database and an authorized demo admin with
an individually assigned credential. Keep passwords out of shell history and
release output.

```sh
python -m deploy.database roles
python manage.py migrate --settings=config.settings.migration --noinput
python manage.py seed_demo --profile demo --seed 42 --admin "$DEMO_ADMIN"
python manage.py verify_demo --profile demo --seed 42
python -m deploy.database reporting
python manage.py sync_catalog --provider keyword
python manage.py index_documents --workspace seed-demo-42-a --provider keyword
python manage.py check --deploy --settings=config.settings.production
```

The admin must exist before seeding. For the historical return demonstration,
review section 3 of RET-ELEC v2 in Return policy rules and approve the
seven-calendar-day rule for Electronics. Use the exact pinned source.
Startup runs Gunicorn only. Repeat migrations and catalog verification
explicitly when releasing schema changes. Do not repeat the initial import
on each deploy.

## Verify and roll back

Before a joint rollout, check `/ready/` and confirm both services are awake.
Watch the PostgreSQL deployment transition before sending traffic to Web.
If two database instances appear active on the same volume, suspend smoke
requests and investigate deployment status and logs before proceeding.

For the automated setup, check the latest PostgreSQL release in the logs.

```sh
railway logs -s analyst-postgres --lines 100 --filter "Database release complete"
railway volume list --json
railway metrics -s analyst-postgres --memory --volume --since 1d --raw --json
railway metrics -s agentic-rag-sql-analyst --memory --since 1d --raw --json
```

Record `database_bytes` from the release log. This measures the application
database at startup. Use the volume reading for capacity planning because
it also includes WAL and other cluster files. Expect `demo_created=False`
on a restart of an initialized volume. Confirm the final server is ready
after the temporary migration server shuts down.

On the public HTTPS origin, check `/ready/` and open `/overview/`. Run the
Net Sales comparison, the electronics follow-up and the historical approved
return comparison. Open evidence and the manual Net Sales report. Recheck
after sleep and after one restart or redeploy. Test AI quota exhaustion
using the isolated PostgreSQL test ledger without consuming live quota.
Record web and database memory peaks, PostgreSQL database size and actual
volume usage. Report cold and warm request times separately. Confirm zero
charges against Railway billing and retain at least 25% volume headroom.

Before a schema release, take a PostgreSQL custom-format logical backup and
verify its restore into a separate disposable database using the same
PostgreSQL and pgvector versions. Keep the dump in private storage and use
the configured operator credentials through a secure libpq service or
environment. For a portable restore, use `pg_dump --format=custom --no-owner
--no-privileges`, then `pg_restore --exit-on-error --no-owner --no-privileges`
into an empty database. Reapply the least-privilege roles and reporting
grants against the restored database before running the demo as the web
role. Test authorized and denied workspace reads. Application rollback alone
is suitable for a backwards-compatible schema. For an incompatible migration,
stop writes, restore to a new database, verify, repoint the web and reader
URLs, then redeploy the previous verified image.

The HSTS preload flag stays off for the Railway-managed domain. Record the
Django preload advisory when running the deployment check.

[Railway Free plan](https://docs.railway.com/pricing/free-plan) ·
[Railway service variables](https://docs.railway.com/variables) ·
[Private networking](https://docs.railway.com/networking/private-networking) ·
[Deployment health checks](https://docs.railway.com/deployments/healthchecks) ·
[Django production secret key](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/#secret-key) ·
[Cloudflare Workers AI API setup](https://developers.cloudflare.com/workers-ai/get-started/rest-api/)
