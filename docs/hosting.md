# Hosting options

[Back to README](../README.md)

Where SupportDesk AI can run, compared on the limits that matter for it. Prices and limits were read from each provider's own pages on 28 December 2026 (links below); they change often, so check again before signing up. Nothing has been chosen or paid for.

## What the app needs

| Part | Memory | Notes |
| --- | --- | --- |
| API (one uvicorn process) | about 760 MiB in the local arm64 Docker trial | Loads the embedding model to embed chat questions |
| Celery worker (one process) | about 830 MiB after ingest, peak near 1.0 GiB | Loads its own copy of the model to embed documents |
| Next.js (standalone) | about 58 MiB in the local arm64 Docker trial | Server-rendered pages and the `/api` rewrite |
| PostgreSQL 16 with pgvector | small | Demo data is a few MB |
| Redis | small | Rate limits, budgets, chat locks and the Celery queue |

The earlier Mac virtualenv figures were about 175 MB before the model loads, about 960 MB after the first question, and about 1,030 MB after embedding 64 long passages. A later local arm64 Docker trial of the production Compose stack used **about 1.85 GiB total** after the embedding model had loaded. That trial ran on Docker Desktop, which was also running other containers, and it has not been repeated on a server. A 4 GB machine still fits the stack with room to spare.

Two more constraints:

- **The worker has to run all the time.** Platforms that only run web services, or stop containers when no HTTP request is in flight, can't host it.
- **Cold starts load the model.** Loading took about 4.5 seconds locally, so scale-to-zero platforms add that to the first request after an idle period.

## Whole-app hosts

| Option | Cost | What you get | Fits? |
| --- | --- | --- | --- |
| [Oracle Cloud Always Free](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm), Ampere A1 VM | Free | 2 OCPUs and 12 GB memory in total (Arm), 200 GB of block storage | **Yes**, the whole Compose stack on one VM. Caveats: Arm. The images built for `linux/arm64` in a local trial, and that trial used about 1.85 GiB. Oracle may reclaim an Always Free instance that is idle for 7 days (95th-percentile CPU and network under 20%, and memory under 20% on A1). A quiet demo could hit the CPU and network tests. Memory is still to be measured on the VM itself. |
| [Hetzner Cloud](https://www.hetzner.com/cloud/cost-optimized/) CX23 / CAX11 | Paid: €5.99 / €6.49 a month plus VAT | 2 vCPU, 4 GB, 40 GB NVMe, 20 TB traffic | **Yes**, the whole stack on one VM. Hetzner's own page lists both as "not available" today; larger plans cost more. |
| [Fly.io](https://fly.io/docs/about/pricing/) | Free plan covers $5 of usage a month (with a card); beyond that paid | `shared-cpu-1x` 1 GB is $6.70 a month, `shared-cpu-2x` 2 GB is $13.39, up to 3 Machines on the Free plan | **Paid.** The API and worker each need more than 1 GB at peak, so 2 GB Machines: about $27 a month for those two, plus Next.js and a database, minus the $5. |
| [Railway](https://docs.railway.com/reference/pricing/plans) | Free plan: 0.5 GB RAM per service. Hobby: $5 a month including $5 of usage | Usage at $10 per GB of RAM a month and $20 per vCPU a month | Free: **no**, 0.5 GB is under the model's need. Hobby: **paid**, roughly $25 a month in RAM alone for 2.5 GB, plus CPU. |
| [Render](https://render.com/docs/free) | Free web services: 512 MB, spin down after 15 idle minutes. Paid 2 GB instance: $25 a month | Free Postgres expires after 30 days; free Key Value is in memory only; background workers have no free plan | Free: **no**, 512 MB and no free worker. Paid: two 2 GB services (about $50 a month) plus a database. |
| [Hugging Face Spaces](https://huggingface.co/docs/hub/spaces-overview) | CPU Basic hardware is free, but creating a Docker Space needs a paid account plan | 2 vCPU, 16 GB, 50 GB disk that isn't persistent; sleeps when unused | **Paid**, and one container only: Postgres, Redis and uploads would live elsewhere. |
| [Google Cloud Run](https://cloud.google.com/run/pricing) | Free tier per month (request-based billing): 180,000 vCPU-seconds, 360,000 GiB-seconds, 2 million requests | Scales to zero | **Poor fit.** At 2 GiB the free memory covers about 50 hours of running instances a month, each cold start reloads the model, and the always-on worker doesn't fit a request-driven service. |

## Managed data services (free tiers)

These could replace the database, Redis or the bucket on any of the hosts above.

| Service | Free limits | Fit |
| --- | --- | --- |
| [Neon](https://neon.com/pricing) Postgres | 1 GB storage and 100 compute-hours a month per project, 5 GB egress; scales to zero after 5 idle minutes | Fits the demo data. Waking from zero adds latency to the first query. |
| [Supabase](https://supabase.com/pricing) Postgres and storage | 500 MB database, 1 GB file storage, 5 GB egress, 2 active projects; paused after a week of inactivity | Fits the demo data. A quiet demo would be paused after a week. |
| [Cloudflare R2](https://developers.cloudflare.com/r2/pricing/) | 10 GB-month storage, 1 million writes and 10 million reads a month, free egress | Fits uploads easily (`STORAGE_BACKEND=s3`). |
| [Upstash Redis](https://upstash.com/pricing/redis) | 256 MB, 500,000 commands a month, 10 GB bandwidth | **No** for this app: a Celery worker polls its broker continuously and would use up 500,000 commands within days (an estimate, not measured), before counting rate limits and budgets. |

## Ways to lower the memory

If the target must be a 1 to 2 GB machine, the model's memory is the thing to cut. Each of these changes behaviour, so none is done without a decision:

- **Run one process that embeds.** The API could hand question embedding to the worker, so only one copy of the model is loaded, at the cost of a queue round trip on every chat question.
- **A smaller or quantized model** (for example an ONNX int8 build of the same model). Every document would need re-embedding, and retrieval quality would need re-checking against the evaluation set.
- **A hosted embedding API.** No model in memory, but another paid dependency and another place customer text goes.

## Decision

Waiting on the project owner. The only option that runs everything for free is the Oracle Cloud Always Free Arm VM, with the reclamation and arm64 caveats above. Everything else that fits costs money, and nothing paid is chosen without asking first.
