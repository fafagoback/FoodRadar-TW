# FRT repository instructions

- Website changes: build and deploy only. Do not add automatic functional acceptance, regression tests, browser tests, SQL tests, or product/history requests to website deployment.
- Optional test workflows run only when manually requested by the owner. Do not restore automatic triggers.
- The direct website deployment reuses static published version metadata and does not perform database operations, data retirement, cleanup, or crawling.
- The separate data-publication handoff retains its existing data safeguards.
- main is the test site. release is production; do not promote unless explicitly requested.
