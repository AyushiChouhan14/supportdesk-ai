# Before deployment

[Back to README](../README.md)

The project runs locally today. These are the changes needed before deploying it anywhere shared.

- **Per-IP login rate limit behind a proxy.** The per-IP limit keys on `request.client.host`. Behind the Next.js rewrite or a load balancer, that is the proxy's address, so all users share one bucket and a single noisy client can lock everyone out of sign-in. Before deploying, run uvicorn with `--proxy-headers --forwarded-allow-ips=<your proxy's IPs>` (never `*`), make sure the outermost proxy overwrites `X-Forwarded-For` instead of appending what the client sent, and add a test that a spoofed `X-Forwarded-For` from an untrusted peer is ignored.
- **Shared storage for uploads.** `UPLOAD_DIR` is local disk, which only works while the API and the worker share a machine. On separate hosts or containers, mount the same volume at `UPLOAD_DIR` in both, or replace `LocalFileStorage` (`app/core/storage.py`) with object storage such as S3 and keep the same key layout. Back it up with the database: a ready document's chunks survive without the file, but it can't be reprocessed.
- **Pin and pre-download the embedding model.** Set `EMBEDDING_MODEL_REVISION` to a commit hash and download the model into the worker image at build time, so workers don't fetch from Hugging Face on start and vectors don't change silently. Changing the model means re-embedding every document.
- **Worker sizing.** Each worker process holds the model in memory (about 0.5 GB). A maximum-size 5 MB text file took about 2 minutes on a laptop CPU; the task's time limit is 10 minutes. Scale the `documents` queue separately from other tasks.
- **API sizing.** Each API process loads the embedding model for chat questions (about 0.5 GB), so count it when choosing the number of uvicorn workers.
- **Streaming through proxies.** Chat replies are server-sent events. The API sends `Cache-Control: no-cache, no-transform` and `X-Accel-Buffering: no`; any other proxy in front of it must not buffer `text/event-stream` responses or time out an open reply in under `LLM_TOTAL_TIMEOUT_SECONDS`.
- **A real LLM.** Set `LLM_PROVIDER=openai` with a key from a secret store. The mock provider is refused in production.
- **Vector index at scale.** Exact search per store is fine for thousands of chunks. Before adding an HNSW index, measure recall with store filtering (pgvector's iterative index scans, or a separate index per large store).
