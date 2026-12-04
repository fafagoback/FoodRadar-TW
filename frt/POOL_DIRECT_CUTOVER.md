# FRT pool direct PostgreSQL cutover — staging only

No website or serving DB change. No scheduled workflow is added by this patch.

1. The private dispatcher migration `frt_direct_pool_inactive_private_role` has been applied to pool project `unapiwajmgqqtdkixaab`. The runner role is NOLOGIN until credentials are provisioned; no task rows were changed. The owner role has only FRT pool grants and RLS policies. Do not apply the migration a second time.
2. Set a generated password for `frt_pool_runner` with psql's `\\password frt_pool_runner` (do not log it). Add the dedicated Supavisor transaction pooler DSN as GitHub Actions repository Secret `FRT_POOL_DATABASE_URL`. Use the dashboard Connect host, username `frt_pool_runner.unapiwajmgqqtdkixaab`, database postgres, port 6543; SSL verify-full. Never use postgres/service_role credentials. Restrict the secret to trusted workflows; the static credential replaces the previous cryptographic GitHub OIDC identity guarantee.
3. Run existing crawl.yml verify mode, which does not crawl or clear pools. Run a read-only SQL role/connection status check and compare both pools' status, then test full seed/claim/retry/finalize/reset semantics on a disposable DB before switching main.
4. Merge only after credentials and end-to-end verification. Old Edge functions remain deployed for rollback/FR, but FRT production code must never fall back to them.

Verified with SET LOCAL ROLE frt_pool_runner: crawl status returned pending=4278, running=258, completed=45541; DB status empty; anon/authenticated cannot execute; runner cannot SELECT FR or FRT pool tables; owner cannot SELECT FR. Open checks: GitHub Secret provisioning, real Supavisor login, disposable concurrent dispatch, and end-to-end Actions smoke test. The website and publisher still use Edge Functions (separate work).
