# FRT task pool without Edge Functions

The original direct-login design was not activated: the runner role has NOLOGIN and no password. This version uses the existing GitHub OIDC token and Supabase's Data API `/rest/v1/rpc/frt_pool_rpc`, with the public publishable API key. No new GitHub Secret or paid service is required.

- `pool_direct.sql`: the already deployed least-privilege dispatcher and role migration.
- `pool_oidc.sql`: the verified JWT authentication and RPC migration. Fetch GitHub JWKS only from its fixed HTTPS endpoint; cache with bounded refresh and expiry. Strict RS256, audience, immutable repository subject, workflow, branch, run and expiry validation. Anonymous requests cannot access the raw dispatcher, tables or signing-key cache.
- `bootstrap.py`: FRT-only transport overrides. Original FR source and retry/lease algorithms stay unchanged. No Edge fallback.
- `tests/pool_fixture_live.py`: isolated 15-worker lifecycle regression.
- `tests/pool_rpc_live_smoke.py`: read-only real main workflow smoke. Run the existing crawl workflow in verify mode, never crawl for this test.

The first authentication test correctly denied unsigned requests but rejected the real token because GitHub uses immutable numeric-ID subject format. The corrected read-only test run 47254026241 passed real signed token, missing/malformed token, altered signature, altered claims, wrong audience and repeated calls. Five repeat calls median 611.4 ms; this is authentication-only HTTP latency, not a complete crawl throughput benchmark.

Do not reuse the old password-based staged adapter. Do not run the SQL migration twice. Serving database and website/publish Edge Functions are intentionally outside this pool cutover.

## Cutover verification, 2026-12-04
- Isolated PostgreSQL lifecycle run 47262174080 passed: 15 crawler workers and 15 DB workers, 120 unique stores in each stage, retry/idempotency/finalization/resume/reset/access tests; 11 shared transport unit tests passed.
- Main workflow run 47262410204 passed: actual bootstrapped crawler and DB clients used the new RPC; all production crawl, publish and deployment jobs skipped. Removed one-time push trigger afterward. Existing scheduled configuration was not changed.
- No full production crawl or production clear operation was executed. Serving DB/publisher and website remain separate work.
