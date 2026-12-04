# FRT pool direct PostgreSQL cutover — staging only

No website or serving DB change. No scheduled workflow is added by this patch.

1. Apply `frt/pool_direct.sql` on pool project `unapiwajmgqqtdkixaab` ONLY after reviewing grants and testing against a disposable copy.
2. Set a generated password for `frt_pool_runner` with psql's `\\password frt_pool_runner` (do not log it). Add the dedicated Supavisor transaction pooler DSN as GitHub Actions repository Secret `FRT_POOL_DATABASE_URL`. Use the dashboard Connect host, username `frt_pool_runner.unapiwajmgqqtdkixaab`, database postgres, port 6543; SSL verify-full. Never use postgres/service_role credentials. Restrict the secret to trusted workflows; the static credential replaces the previous cryptographic GitHub OIDC identity guarantee.
3. Run existing crawl.yml verify mode, which does not crawl or clear pools. Run a read-only SQL role/connection status check and compare both pools' status, then test full seed/claim/retry/finalize/reset semantics on a disposable DB before switching main.
4. Merge only after credentials and end-to-end verification. Old Edge functions remain deployed for rollback/FR, but FRT production code must never fall back to them.

Known open checks: GitHub secret is not yet provisioned; actual connection/pooler authentication, SQL migration, SQL permission isolation, real concurrent dispatch, and GitHub Actions smoke test have not yet run. The website and publisher still use Edge Functions (separate work).
