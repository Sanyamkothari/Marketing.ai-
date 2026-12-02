# Campaign Manager.ai on Floci (a pretend AWS on this laptop)

[Floci](https://floci.io) is a free AWS emulator. It answers the same calls Amazon does (S3, KMS,
Parameter Store, Secrets Manager, SNS, ...) on `http://localhost:4566`, so the app can run in the
**same shape as a real AWS deployment** with no AWS account and no bill.

## Run it

```bash
make floci-up     # once per restart: Floci + Postgres, create the AWS pieces, migrate, check
make floci-run    # the app on http://localhost:8002
make floci-down   # stop (the database is kept)
```

Docker Desktop must be running. In the Claude app, the `campaign-manager-floci` entry in
`.claude/launch.json` is `make floci-run`.

The laptop version (`make run`, SQLite, files in `data/`) is unchanged and still works on its own.
The two do not share people or campaigns: the Floci one starts empty and asks you to set up the
organisation.

## What is where

| On real AWS (`make aws-deploy ENV=dev`) | On Floci (here) |
|---|---|
| ECS Fargate runs the app's container | `run.sh` runs the same app with uvicorn |
| The task definition sets 3 variables | `env.sh` sets the same 3, plus "use Floci" |
| Parameter Store `/marketing-ai/dev/*` holds the settings | the same paths, inside Floci |
| Secrets Manager `marketing-ai/dev/app` holds the database address and salts | the same secret, inside Floci |
| S3 `marketing-ai-dev-<account>` holds uploads, runs, models (KMS-encrypted) | the same bucket, inside Floci |
| S3 `...-audit` with Object Lock holds audit exports | the same, inside Floci |
| SNS `marketing-ai-dev-alerts` gets alerts | the same, inside Floci |
| RDS for PostgreSQL 16 holds people, campaigns, runs | a Postgres 16 container on `127.0.0.1:55434` |
| `make aws-bootstrap` migrates and checks permissions | `up.sh` runs that same script |

So the app reads **every** setting the way a deployed task does (`MARKETING_AI_SETTINGS_SOURCE=aws`).
If it works here, the settings, bucket names, secret layout and database migrations are right.

## The four differences (on purpose)

Marked `LOCAL` in `provision.py`:

1. **Training runs inside the app** (`job_backend=thread`), not as a SageMaker job: Floci accepts
   SageMaker calls but does not run the training container.
2. **Schedules run inside the app** (`scheduler_backend=local`), not EventBridge: there is no ECS
   task for EventBridge to start.
3. **No load balancer**, so `trusted_proxy_hops=0` (deployed: 1).
4. **The AI is the built-in test model** (`llm_backend=fake`) until someone connects a real one on
   the Connections page, exactly as on a fresh deployment.

## Not deployable yet: what still lives on the app's own disk

Found while setting this up, not fixed. On ECS a task's disk is wiped on every restart, so anything
here is lost when the service restarts or scales:

- the saved AI connection (`engine/aws_connection.py`, under `data_dir`)
- the MCP link signer key (`api/mcp/http.py`)
- privacy export files (`api/routes/privacy.py`) and the agent ledger (`engine/agentic/ledger.py`)

On Floci these go to `data/floci/`. Each needs moving to S3, Postgres or Secrets Manager before
a real deployment keeps them.

## Safety

- Only `127.0.0.1` ports: nothing is reachable from the network.
- The AWS keys are the dummies `test`/`test`. `provision.py` refuses to run unless
  `AWS_ENDPOINT_URL` points at this computer, so it cannot write to real AWS.
- The database password in `docker-compose.yml` is a local-only dummy. The salts and encryption key
  in the Floci secret are random, made once, and never printed.
