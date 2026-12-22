# ADR 0003 — Server credentials, consent and erasure

## Decision

Run exactly one API server process because the registry, state bus and daily sweep share in-process locks.

Registration creates a UUIDv4 and a bearer token from 32 random bytes. The server saves only the token's SHA-256 hash and compares digests with `compare_digest`. All routes that take a user ID require its token before using personal data or task quota. The global limit is 100 registrations per fixed hour. A clock rollback cannot reopen the window. One client can exhaust the allowance.

`CONSENT_DIR` holds credentials, the registration count, consent history and erasure markers. Compose mounts it on a dedicated writable volume at `/data/consent`. Keep that volume with the other data volumes across deployments.

## Consent

Telemetry, coach and model training start off. The ledger records each decision with its age band, policy version and server time. Under 16, all three stay off and the ID cannot move to an older band. At 16–17, only telemetry and coach are allowed. Adults can choose all three. A younger declaration revokes disallowed grants even when the requested grant is refused. Nothing trains on user data.

The latest decision for each purpose applies. A damaged row with no reliable decision cancels prior grants. The server keeps the evidence and separates the next entry with a newline. A valid later decision can grant access again within the age rules.

Telemetry checks consent under the lock through the append. Chat requires coach consent. Each provider call checks the same grant just before sending, then releases the lock for the call. Withdrawal cannot recall a request already sent. Its answer may still reach the client, but no later call or saved exchange can use the withdrawn grant. A moderation block at either step returns the crisis signpost. Withdrawal leaves existing history available for export or deletion.

## Erasure and retention

Delete first writes a marker named for the SHA-256 digest of the lowercase ID, containing the erasure time. Writers check it under their store locks. Delete clears telemetry, chat, task registry, task quota and state bus, then removes the ledger and finally the credential. After a partial failure only deletion can use the token. Retry with the same token.

The server sweeps five seconds after startup and daily thereafter. The manual retention command runs the same sweep. `RETENTION_DAYS` defaults to 30 days for telemetry, chat and idle registry and state files. An unreadable file is skipped and logged without its path. A worker startup failure leaves the API available. Consent history and credentials persist until explicit deletion. The marker and aggregate registration counter remain.

## Known limits

- Old client-made IDs cannot be claimed. There are no real users yet.
- Response timing is not guaranteed constant.
