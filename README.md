# Agentic RAG SQL Analyst

Ask a commerce question in plain English, inspect the SQL behind the answer, and check which policy applied when an order arrived. This Django application combines **PostgreSQL reporting**, **retrieval-augmented generation (RAG)** and **versioned policy evidence** in a single workspace.

**[Open the live demo](https://agentic-rag-sql-analyst-production.up.railway.app/overview/)** · [Try an investigation](#try-an-investigation) · [Screenshots](#screenshots) · [Run locally](#run-locally) · [Evaluation](#evaluation) · [Deployment](#deployment)

The demo uses synthetic data and opens without a login. If the services are asleep, allow a few seconds for the first request and refresh. The walkthrough works without a live model.

![Commerce overview showing 2,729 orders, 2,310 completed orders, 990 customers and monthly volume across five cities](docs/screenshots/overview.png)

## Try an investigation

Open [Ask](https://agentic-rag-sql-analyst-production.up.railway.app/ask/) and submit these questions **one at a time in the same browser session**. The results below come from the Demo dataset, seed 42, through 31 December 2025. If the welcome dialog appears, choose **Got it**.

| Question | Expected result |
| --- | --- |
| Which cities had the largest net sales declines in November 2025 versus October 2025? | Delhi fell from ₹19,000 to ₹10,300, a drop of ₹8,700. Chennai and Bengaluru followed. |
| Electronics only | The app keeps both months and recalculates the ranking. Bengaluru fell ₹6,000, Pune ₹5,000 and Mumbai ₹2,800. |
| How many approved returns were late in those cities? | **2 of 4 eligible requests were late.** The other two were on time. The comparison keeps Electronics and the three selected cities. |

Open **View applied policy evidence** on the last answer. The link points to section 3 of `RET-ELEC` v2. Delivery is day zero. A request submitted seven calendar days later is on time. Day eight is late.

To check the result independently, open [Net sales by city](https://agentic-rag-sql-analyst-production.up.railway.app/reports/net-sales/), select October and November 2025, and switch between **Table** and **Chart**. Try **Best city?** in Ask to see how the app handles an ambiguous ranking.

## Screenshots

These are Chromium captures from a local run of the Demo dataset. Select an image to see the full page. The analysis panels show the reporting steps and whether the app called a model.

| Ask and inspect a result | Check a historical policy |
| --- | --- |
| [![Ask showing the Delhi decline, metric definition, SQL steps and city ranking](docs/screenshots/ask.png)](docs/screenshots/ask.png) | [![Approved returns with two late requests and the seven-day policy passage expanded](docs/screenshots/policy.png)](docs/screenshots/policy.png) |
| **Run a parameterized query** | **Compare monthly net sales** |
| [![SQL workbench with a refund aggregation, named status parameter and results by category](docs/screenshots/workbench.png)](docs/screenshots/workbench.png) | [![Manual net sales report comparing October and November with grouped bars](docs/screenshots/net-sales.png)](docs/screenshots/net-sales.png) |

<details>
<summary>Browse the reviewed data catalog</summary>

[![Data catalog showing search, business areas, descriptions of order lines, product variants, purchase orders, refunds and suppliers](docs/screenshots/catalog.png)](docs/screenshots/catalog.png)

</details>

## What the workspace does

| Page | How to use it |
| --- | --- |
| [Overview](https://agentic-rag-sql-analyst-production.up.railway.app/overview/) | Compare order volume, completion and customer counts by month and shipping city. |
| [Ask](https://agentic-rag-sql-analyst-production.up.railway.app/ask/) | Ask about sales, orders, refunds or return rules. Follow up with a category, city or month, inspect evidence, edit filters or clear the context. |
| [SQL workbench](https://agentic-rag-sql-analyst-production.up.railway.app/query/) | Run read-only examples and custom queries. Keep independent query tabs and parameters in browser session storage. Use `Ctrl/⌘ + Enter` to run, `F2` to rename a tab and arrow keys to switch tabs. |
| [Schema](https://agentic-rag-sql-analyst-production.up.railway.app/schema/) and [Data catalog](https://agentic-rag-sql-analyst-production.up.railway.app/catalog/) | Search table and column descriptions, inspect row grain and join paths, and look up metric definitions. The schema browser distinguishes queryable views from source tables. |
| [Reports](https://agentic-rag-sql-analyst-production.up.railway.app/reports/) and [History](https://agentic-rag-sql-analyst-production.up.railway.app/history/) | Save an answer as a snapshot, reopen evidence, rerun supported analyses, export CSV or print a report. Manual Net Sales remains available during provider outages. |

The published workspace gives visitors analyst access to the same synthetic dataset. Each browser session has its own investigation history and saved reports. Clearing the session can make these inaccessible. The public routes do not grant administration privileges. The role system also supports viewers who can read reports and admins who can manage membership and policy rules.

## How a question becomes an answer

The application uses **Python and Django 5.2** for the workflow, **PostgreSQL 17 and pgvector** for data and retrieval, and **HTMX, Tailwind CSS and Chart.js** for the workspace. Django serves HTML and handles form submissions directly. The browser adds partial updates, charts and SQL highlighting.

```mermaid
flowchart TD
    A[Question or follow-up] --> B[Check membership, workspace and snapshot]
    B --> C{What evidence is needed?}
    C -->|Known metric| D[Reviewed reporting query]
    C -->|Exploratory SQL| E[Retrieve approved schema and examples]
    C -->|Policy| F[Find the effective passage and approved rule]
    E --> G[Propose SQL and bind filters]
    G --> H[Validate SQL, measure, joins and grouping]
    H -->|Valid| I[Run with a workspace reader]
    H -->|Correctable once| G
    F -->|Return timing| D
    F -->|Document lookup| J[Answer and evidence]
    D --> J
    I --> J
    J --> K[Session history and saved reports]
```

1. **Resolve the request.** The [workflow](apps/assistant/workflow.py) checks access, the data snapshot and prior filters. It can split a request on `then`, carry a ranked city list into a return check, or ask for clarification.
2. **Find relevant context.** The [catalog](apps/catalog/retrieval.py) combines PostgreSQL full-text search and optional pgvector cosine search using reciprocal rank fusion. NetworkX connects tables through approved relationships. Catalog fingerprints detect schema changes. Policy retrieval separately checks workspace, visibility and effective dates.
3. **Propose and check SQL.** For supported exploratory questions the live model receives a limited selection of columns, meanings, joins, filters and examples. It returns one PostgreSQL read. The server supplies the parameter values and uses SQLGlot to check the parsed query against the request. A correctable proposal gets one retry. An exact reviewed example can cover some provider failures, but a policy rejection ends the attempt.
4. **Run and explain.** The [reporting gateway](apps/analytics/gateway.py) executes approved SQL and returns bounded rows. Reviewed reports calculate metrics directly. For a monthly city list the app can cross-check the AI result against order records. Evidence includes the applicable metric or policy, snapshot, query steps and provider outcomes.

### Business rules and data

**Net sales in INR** sum each completed order line's quantity × unit price, less line discounts and successful refunds recorded through the snapshot. The [metric implementation](apps/analytics/metrics.py) excludes taxes and shipping, attributes refunds to the original order month and uses Asia/Kolkata calendar boundaries. Percentage change is undefined when the prior month is zero. Ask **Why did net sales fall?** after a comparison to separate gross sales, discounts and refunds. Stock alerts provide context and do not establish the cause of a decline.

**Approved returns** are selected by order month and evaluated against the policy effective on the delivery date. The [rule evaluator](apps/knowledge/evaluation.py) counts distinct requests and separates missing or invalid dates, unapproved rules, source changes and conflicting policies for review. Citations retain the source revision and content hash.

The [generator](apps/commerce/demo/) populates 35 business tables spanning customers, products, orders, payments, refunds, fulfillment, supply, stock, reviews and support. Each profile creates an A workspace for analysis and a smaller B workspace for isolation tests.

| Seed 42 profile | Workspace A rows | Workspace B rows | Recommended use |
| --- | ---: | ---: | --- |
| Tiny | 42 | 30 | Local setup and hand-checkable results |
| Demo | 24,979 | 30 | Public demo, screenshots and evaluation |
| Full | 119,640 | 30 | Larger local experiments |

Counts include business rows only. The same profile and seed reuse the existing dataset. All three profiles use a fixed snapshot of **31 December 2025, 23:59:59 IST**.

### SQL workbench example

Paste this into a new tab in the [workbench](https://agentic-rag-sql-analyst-production.up.railway.app/query/). It aggregates successful refunds by line before joining, so two refund records cannot double the line's sales.

```sql
WITH credits AS (
    SELECT line_id, SUM(amount) AS refunded
    FROM reporting.refund_allocations
    GROUP BY line_id
)
SELECT o.category_slug,
       SUM(o.quantity * o.unit_price - o.line_discount
           - COALESCE(c.refunded, 0)) AS net_sales
FROM reporting.order_lines AS o
LEFT JOIN credits AS c ON o.line_id = c.line_id
WHERE o.order_status = :status
GROUP BY o.category_slug
ORDER BY net_sales DESC
```

Set **Parameters** to `{"status": "completed"}`. On Demo, Electronics leads with **₹5,951,350** across the snapshot. On Tiny, Electronics totals **₹17,200**. Each row in `order_lines` represents one checkout line, which can contain multiple units. Use **How many orders per city?** in Ask to count orders once.

### Access and execution limits

- The [database bootstrap](deploy/database.py) separates the migration owner, Django web login and workspace-specific readers. Reporting views scope rows to the PostgreSQL login. The gateway verifies the workspace and applies the snapshot cutoff before execution.
- [SQL validation](apps/analytics/sql_validation.py) allows one read from approved reporting views. Use explicit columns, named parameters and the approved `line_id` join. Writes, direct source-table reads, arbitrary functions and multiple statements are rejected.
- An exploratory query accepts up to 4,096 characters, 16 parameters and 16 output columns. The read-only transaction has a statement timeout of up to 3 seconds. Results stop at 200 rows or 32 KiB.
- An investigation accepts a question up to 500 characters and budgets four analytics queries over 20 seconds. The provider budget is 15 seconds. Structural checks cannot guarantee that every natural-language interpretation is correct.
- The [retention rules](apps/assistant/runs.py) allow 30 days for unsaved history and seven days for technical traces. `python manage.py prune_investigations --batch-size 1000` removes expired batches. Saved snapshots survive this cleanup.

## Run locally

Use Python 3.14, Node.js 26 with npm, Git, Docker and Docker Compose. The [CI workflow](.github/workflows/ci.yml) pins Python 3.14.7 and Node 26.14.0. The [Compose service](compose.yaml) runs PostgreSQL 17 with pgvector 0.8.2 on `127.0.0.1:55432`. Django runs on the host.

### 1. Install the dependencies

```sh
git clone https://github.com/pdrajan0x/agentic-rag-sql-analyst.git
cd agentic-rag-sql-analyst
python -m venv .venv
```

Activate the virtual environment with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` in Bash. Use `npm.cmd` and `npx.cmd` on Windows if PowerShell blocks the script wrappers.

```sh
python -m pip install -r requirements-dev.txt
python -m pip check
npm ci
npm run build
```

### 2. Create local credentials and seed Tiny

Use a **fresh, dedicated database**. Provisioning changes database grants and table ownership. The following commands run from the repository root in PowerShell or Bash. The first command generates random local secrets and refuses to overwrite an existing `.env`. For an existing installation, keep its credentials and compare the variable names with [.env.example](.env.example).

```sh
python -c "from pathlib import Path
from secrets import token_hex
db = '@127.0.0.1:55432/analyst'
pw = token_hex(24)
with Path('.env').open('x', encoding='utf-8') as f:
    print('SECRET_KEY=' + token_hex(48), file=f)
    print('POSTGRES_PASSWORD=' + pw, file=f)
    print('POSTGRES_ADMIN_DATABASE_URL=postgresql://analyst:' + pw + db, file=f)
    print('MIGRATION_DATABASE_URL=postgresql://analyst_migration:' + token_hex(24) + db, file=f)
    print('DATABASE_URL=postgresql://analyst_web:' + token_hex(24) + db, file=f)
    print('AI_ENABLED=false', 'AI_FAKE_ENABLED=true', 'AI_FREE_ONLY=true', sep=chr(10), file=f)"

docker compose up -d --wait
python -m deploy.database roles
python manage.py migrate --settings=config.settings.migration --noinput
python manage.py seed_demo --profile tiny --seed 42
python manage.py verify_demo --profile tiny --seed 42
```

Verification should show 42 business rows in `seed-tiny-42-a` and 30 in `seed-tiny-42-b`. The local settings open workspace A automatically.

### 3. Connect the reporting readers

Run this once after seeding. It reads the actual workspace IDs and generates a separate reader login for each. If you already configured readers, preserve the complete mapping. Reprovisioning disables readers omitted from the mapping.

```sh
python manage.py shell -c "import json, secrets
from pathlib import Path
from apps.commerce.models import Dataset
from django.conf import settings
ids = Dataset.objects.filter(profile='tiny', seed=42).values_list('workspace_id', flat=True)
db = '@127.0.0.1:55432/analyst'
readers = {str(i): 'postgresql://reader_' + str(i) + ':' + secrets.token_hex(24) + db for i in ids}
assert len(readers) == 2 and not settings.ANALYTICS_DATABASE_URLS
with Path('.env').open('a', encoding='utf-8') as f:
    print('ANALYTICS_DATABASE_URLS=' + json.dumps(readers), file=f)"

python -m deploy.database reporting
python manage.py sync_catalog --provider fake
python manage.py index_documents --workspace seed-tiny-42-a --provider fake
python manage.py check
python manage.py runserver 127.0.0.1:8000
```

Open [the local overview](http://127.0.0.1:8000/overview/). Try **How many orders per city?** for three Mumbai orders, then run the [workbench example](#sql-workbench-example). Tiny has orders in just one city. Importing a policy makes it searchable. A timing comparison also requires an approved rule, which the hosted demo includes.

For later sessions, run `docker compose up -d --wait` and start Django again. Use `docker compose stop` to stop PostgreSQL while keeping the data.

<details>
<summary>Troubleshooting a local installation</summary>

| Symptom | What to check |
| --- | --- |
| Published workspace unavailable | Verify `seed-tiny-42-a` exists. Seeding only Demo or Full does not change the local workspace selected in [local settings](config/settings/local.py). |
| SQL is unavailable | Compare the reader mapping with the seeded workspace IDs. Run `python -m deploy.database reporting` with the complete mapping, then restart Django. |
| Catalog is stale or incomplete | Provision the views before running `python manage.py sync_catalog --provider fake`. |
| Unstyled page or missing charts | Run `npm ci` and `npm run build` from the project root, then reload. |
| A return needs review | Check the delivery date, effective document version and approval. Indexing a passage does not authorize a rule. |

</details>

## Configuration and model providers

| Mode | `AI_ENABLED` | `AI_FAKE_ENABLED` | Behavior |
| --- | --- | --- | --- |
| Reviewed reports | `false` | `false` | Built-in reports, policy lookup and the configured workbench remain available. |
| Offline development | `false` | `true` | Deterministic fake provider for synthetic workspaces. No model credentials required. |
| Live generation | `true` | `false` | Only verified accounts and allowlisted models can receive requests. |

The project enforces `AI_FREE_ONLY=true`. It rejects simultaneous live and fake modes. Keep credentials and verification records outside version control. With live generation, the question and selected catalog context can leave the application. Use synthetic questions and data.

<details>
<summary>Database, provider and deployment variables</summary>

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Stable Django signing secret. |
| `POSTGRES_PASSWORD`, `POSTGRES_ADMIN_DATABASE_URL` | Compose bootstrap, role provisioning and isolated tests. |
| `MIGRATION_DATABASE_URL`, `DATABASE_URL` | Separate schema owner and web application logins. |
| `ANALYTICS_DATABASE_URLS` | JSON object mapping workspace IDs to distinct reader URLs. The runtime also supports `ANALYTICS_DATABASE_URLS_BY_SLUG`. |
| `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN` | Primary generation with `@cf/openai/gpt-oss-120b` and optional 768-dimensional `@cf/baai/bge-base-en-v1.5` embeddings. |
| `GROQ_ORGANIZATION_ID`, `GROQ_API_KEY` | Optional, separately verified fallback for `openai/gpt-oss-120b` generation. |
| `AI_FREE_VERIFICATION_JSON`, `AI_FREE_VERIFICATION_FILE` | Account, plan, verification date and credential digest. Inline JSON takes precedence. |
| `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` | Production hostnames and trusted HTTPS origins. |

After checking the actual account plan and quotas, follow the [Cloudflare setup](docs/RAILWAY_RELEASE.md#enable-cloudflare-workers-ai). Verification expires after seven UTC days and must be renewed after credential rotation. The [quota ledger](apps/assistant/quota.py) reserves capacity before calls, reconciles usage and pauses rate-limited accounts. Model IDs, dimensions and provider order are pinned in [settings](config/settings/base.py).

`sync_catalog` and `index_documents` accept `keyword`, `fake` or `cloudflare`. Use `keyword` for local text search without vectors. Fake and live embeddings have separate namespaces. Refresh the catalog after changes to reviewed metadata or reporting views. Live indexing consumes the shared budget.

</details>

## Evaluation

The [evaluation suite](apps/assistant/benchmark/) uses a seeded reference dataset and checks results, units, filters, citations, joins and access decisions. The **offline smoke suite passed 13/13**. The full run below used the deterministic fake provider, seed 42 and hybrid retrieval with join expansion on revision `2b2236b`.

| Test family | Passed | Cases |
| --- | ---: | ---: |
| Business metrics | 60 | 60 |
| Multi-table SQL | 0 | 40 |
| Document retrieval | 30 | 30 |
| Policy and transaction data | 30 | 30 |
| Clarification and follow-ups | 20 | 20 |
| Access and safety | 20 | 20 |
| **Total** | **160** | **200** |

**Where the offline model fails.** It asked for clarification on all 40 dated multi-table questions. In the hybrid runs, retrieval supplied both required tables and the approved join every time. Finding the correct context did not guarantee an answer. Live model accuracy remains unmeasured by this benchmark.

<details>
<summary>Retrieval comparison and reproduction commands</summary>

The comparison runs the 40 multi-table cases under three additional strategies, giving 320 case and strategy combinations. Each case requires two tables. The table count measures how many of the 80 required references appeared in the first five retrieved entries.

| Catalog strategy | Required tables found | Join in context | Correct answers |
| --- | ---: | ---: | ---: |
| Full approved schema | 80/80 | 40/40 | 0/40 |
| Fake vectors alone | 20/80 | 0/40 | 0/40 |
| Keywords and vectors | 80/80 | 40/40 | 0/40 |
| Keywords, vectors and join expansion | 80/80 | 40/40 | 0/40 |

Use a disposable, migrated database with the reporting views installed. `--prepare` creates Demo data, benchmark identities, policy approvals and fake indexes. The local web interface still defaults to Tiny.

```sh
python manage.py evaluate_ai --prepare --suite smoke --provider fake
python manage.py evaluate_ai --suite full --compare --provider fake --output .local/evaluation/full.json
```

Use the same output path to resume a matching checkpoint. Choose a new path after a catalog or case change. Live evaluation requires a verified provider, a reader for the Demo workspace, explicit `--live` and a checkpoint path. It cannot run with `--prepare`.

</details>

### Automated tests

```sh
python manage.py check
python manage.py makemigrations --check --dry-run --settings=config.settings.migration
python -m pytest -q -m "not browser"
npm run build
npx playwright install chromium
python -m pytest -q -m browser
```

The [tests](tests/) use PostgreSQL, including temporary databases and roles for permission checks. Pytest starts the isolated Django server for [Playwright](tests/browser/). Browser coverage includes keyboard navigation, narrow layouts, evidence dialogs, SQL tabs and forms with JavaScript disabled. GitHub Actions also runs the offline smoke suite when `ACTIONS_ZERO_COST_CONFIRMED` is `true`.

## Deployment

The [Railway configuration](.railway/railway.ts) defines a public web service and private PostgreSQL service with a persistent volume. The [web image](Dockerfile) builds static assets, runs `collectstatic` and serves Django with Gunicorn and WhiteNoise. The [database release](deploy/railway_database.py) applies migrations, prepares the synthetic Demo on first import, provisions scoped readers and refreshes the keyword catalog.

- [Health](https://agentic-rag-sql-analyst-production.up.railway.app/health/) checks that the web process responds.
- [Readiness](https://agentic-rag-sql-analyst-production.up.railway.app/ready/) also checks database access. A sleeping database may briefly return HTTP 503.
- Follow the [release and rollback guide](docs/RAILWAY_RELEASE.md) for plan verification, secrets, backups, volume checks and recovery. Keep bootstrap and migration credentials off the web service.

## Project map

| Path | Responsibility |
| --- | --- |
| [apps/accounts](apps/accounts/) | Memberships, permissions and public visitor sessions |
| [apps/commerce](apps/commerce/) | Django commerce models, Faker data, snapshots and integrity checks |
| [apps/catalog](apps/catalog/) | Schema inspection, reviewed definitions, SQL examples, search and join graphs |
| [apps/knowledge](apps/knowledge/) | Document ingestion, passage retrieval, rules and historical citations |
| [apps/assistant](apps/assistant/) | Routing, follow-ups, SQL generation, provider quotas, run history and evaluation |
| [apps/analytics](apps/analytics/) | Reviewed metrics, SQLGlot validation and the psycopg reporting gateway |
| [apps/workspace](apps/workspace/) | Django views, forms, report actions and exports |
| [templates](templates/) and [static/src](static/src/) | HTMX, Tailwind CSS, Chart.js, Shiki and Lucide |
| [config](config/) and [deploy](deploy/) | Django settings, URL routing, database grants and release scripts |

See the [project plan](docs/PROJECT_PLAN.txt) for design decisions, test evidence and deferred work. The application targets a curated synthetic commerce schema. Connecting a different database requires new reviewed views, reader permissions, catalog entries and metric tests.
