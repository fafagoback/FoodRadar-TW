# DB16 publication without Edge Functions

- The production publisher uses the fixed SQL Data API RPC with short-lived, GitHub-signed OIDC claims. No repository secret or privileged key.
- The current catalog uses inline packed payloads. Full real-data isolated import run 47263332353 measured 188,612,608 catalog bytes, 188,702,720 added peak bytes; 77,144 stores and 5,089,452 links, all validation receipts passed. Double-generation budget against the then-live database was 399,608,979 bytes, below 450,000,000.
- Every actual release still runs exact disposable PostgreSQL sizing and rechecks live capacity before any upload. Oversized builds fail before publishing; no fallback to an Edge Function or silent removal of data.
- The original Storage externalization helpers are retained for old readers. The new publisher intentionally publishes inline bytes; no Storage write credentials needed. If the inline layout no longer fits, a separately tested smaller representation is required.
- Staging signed RPC read-only acceptance 47263669731 passed. No catalog release data modified during setup.
- config.json's legacy publish_endpoint is no longer used by DB16; remove it alongside the website endpoint migration to avoid triggering a premature Pages deployment.
- Website reader, Pages and retention dependencies are separate work.

- Main real publisher read-only smoke run 47264009736 passed; actual RemoteTransport capacity/version, missing-capacity rejection and invalid chunk SHA rejection. No new generation created. Removed temporary push trigger.
