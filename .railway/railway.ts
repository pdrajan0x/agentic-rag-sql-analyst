import { defineRailway, github, preserve, project, service, volume } from "railway/iac";

export const partial = "analyst-demo";

const repo = github("pdrajan0x/agentic-rag-sql-analyst", { branch: "main" });
const databaseName = "analyst-postgres";
const databaseHost = "${{analyst-postgres.RAILWAY_PRIVATE_DOMAIN}}";
const database = "analyst";

function credential(isSealed: boolean) {
  return {
    generator: '${{secret(48, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")}}',
    isSealed,
  };
}

function databaseUrl(user: string, passwordVariable: string) {
  return "postgresql://" + user + ":${{" + databaseName + "." + passwordVariable
    + "}}@" + databaseHost + ":5432/" + database + "?connect_timeout=5";
}

export default defineRailway((ctx) => {
  const data = volume("analyst-postgres-data", { sizeMB: 500 });
  const postgres = service(databaseName, {
    source: repo,
    build: {
      builder: "DOCKERFILE",
      dockerfilePath: "deploy/postgres.Dockerfile",
      watchPatterns: ["apps/**", "config/**", "deploy/**", "manage.py", "requirements.txt"],
    },
    deploy: {
      sleepApplication: true, requiredMountPath: "/var/lib/postgresql/data",
      restartPolicyType: "ON_FAILURE", restartPolicyMaxRetries: 3,
    },
    volumeMounts: { "/var/lib/postgresql/data": data },
    env: {
      PGDATA: "/var/lib/postgresql/data/pgdata",
      POSTGRES_DB: database,
      POSTGRES_USER: "analyst_bootstrap",
      POSTGRES_INITDB_ARGS: "--auth-local=scram-sha-256 --auth-host=scram-sha-256",
      POSTGRES_PASSWORD: credential(true),
      ANALYST_MIGRATION_PASSWORD: credential(true),
      ANALYST_WEB_PASSWORD: credential(false),
      ANALYST_READER_A_PASSWORD: credential(false),
      ANALYST_READER_B_PASSWORD: credential(false),
      ANALYST_DEMO_PASSWORD: credential(false),
    },
  });

  const web = service(process.env.ANALYST_RAILWAY_WEB_SERVICE || "agentic-rag-sql-analyst", {
    source: repo,
    build: {
      builder: "DOCKERFILE",
      dockerfilePath: "Dockerfile",
      watchPatterns: [
        "apps/**", "config/**", "deploy/**", "static/**", "templates/**", "requirements*.txt",
        "package*.json", "scripts/copy-assets.mjs", "Dockerfile", "manage.py",
      ],
    },
    deploy: {
      sleepApplication: true, healthcheckPath: "/ready/", healthcheckTimeout: 180,
      numReplicas: 1, restartPolicyType: "ON_FAILURE", restartPolicyMaxRetries: 3,
    },
    env: {
      PORT: "8000",
      SECRET_KEY: process.env.ANALYST_RAILWAY_PRESERVE_SECRET_KEY === "true" ? preserve() : credential(true),
      DATABASE_URL: databaseUrl("analyst_web", "ANALYST_WEB_PASSWORD"),
      ANALYTICS_DATABASE_URLS_BY_SLUG: JSON.stringify({
        "seed-demo-42-a": databaseUrl("analyst_reader_a", "ANALYST_READER_A_PASSWORD"),
        "seed-demo-42-b": databaseUrl("analyst_reader_b", "ANALYST_READER_B_PASSWORD"),
      }),
    },
  });

  return project(ctx.projectName || "agentic-rag-sql-analyst", {
    variables: {
      ignore: ["RAILWAY_*", "AI_*", "CLOUDFLARE_*", "GROQ_*", "ALLOWED_HOSTS",
        "CSRF_TRUSTED_ORIGINS", "ANALYTICS_DATABASE_URLS"],
    },
    resources: [postgres, data, web],
  });
});
