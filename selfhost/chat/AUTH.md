# Self-hosted personal email sign-in

This service implements the personal email-code flow of Cindy's public `@cindy/auth-client` v0.1.150. By default an administrator enrolls each address from the server machine. Optional public email signup requires an explicit operator setting. Codes go through the operator's SMTP service. A login opens a session for one device and authorizes the existing chat HTTP and WebSocket interfaces under that same user's actor ID.

## Configure an account

Use the same `--db` path for administration and serving. Install the pinned packages from `requirements.txt` into a virtual environment.

```sh
python server.py --db ./local-state/chat.sqlite init-email engineer@example.org "Project engineer"
```

This prints the new actor ID. To add email sign-in to an existing alpha-1 account and preserve its group memberships, use `bind-email EXISTING_ACTOR_ID engineer@example.org` instead. Both commands reject duplicate mappings.

| Setting | Meaning |
| --- | --- |
| OPEN_CINDY_SMTP_HOST | Operator's mail relay hostname |
| OPEN_CINDY_SMTP_FROM | Sender address accepted by the relay |
| OPEN_CINDY_SMTP_MODE | `starttls` (default) or `tls` |
| OPEN_CINDY_SMTP_PORT | Defaults to 587 for STARTTLS or 465 for implicit TLS |
| OPEN_CINDY_SMTP_USER, OPEN_CINDY_SMTP_PASSWORD | Both set when the relay requires authentication. Supply from deployment secrets. |
| OPEN_CINDY_EMAIL_SIGNUP | `0` (default: pre-enrolled accounts only) or `1` (operator-enabled personal email signup). |
| OPEN_CINDY_AUTH_REGION | `global` (default) or `cn`, matching the intended client build |

Both TLS modes verify the server certificate. For an isolated local SMTP receiver, set mode `loopback`, port to the local receiver, and host to a literal loopback IP; this mode rejects credentials. Without a mail relay the service leaves the email provider disabled. The isolated automated tests inject their own in-memory mailbox or run a local SMTP receiver.

Start with `python server.py --db ./local-state/chat.sqlite serve --port 3018`. Use the same origin for the client's auth API and chat API and configure its region/realm discovery to point only to the intended self-hosted service. Auth paths start with `/api` and chat paths with `/v1`. Shipping builds can require trusted HTTPS. This service by itself does not configure upstream clients' many other endpoints.

## Implemented contract

| Request | Result |
| --- | --- |
| GET /api/auth/providers | Region, email availability, email attribution and empty social providers |
| POST /api/auth/discovery | Available personal email-code method for syntactically valid addresses |
| POST /api/auth/sso/discovery | ORG_SSO_NOT_FOUND, allowing the official client to continue with personal login |
| POST /api/auth/email/request-code | Queues mail for enrolled addresses; unknown addresses receive mail only if public signup is explicitly enabled. The response does not reveal enrollment. |
| POST /api/auth/email/verify-code | On successful proof, returns `status: ok` for an existing account. For a new account with signup enabled and `signup_confirmation_v1`, returns a short-lived device-bound `signup_required` ticket without credentials. |
| POST /api/auth/signup | With signup enabled, consumes the unexpired ticket on the original device after the user confirms creation; one-time use. Existing accounts are reused if enrolled in the meantime. Older clients that do not advertise confirmation retain the upstream verify-and-signup contract. |
| GET /api/me | Authenticated personal membership, passport ID and available identities |
| POST /api/auth/refresh | Rotates the refresh credential and access token together for the original device ID |
| POST /api/auth/logout | Revokes that login on the server, including future refreshes |

The six-digit one-time code expires after 10 minutes and allows five wrong guesses. A new code invalidates its predecessor. Request limits are one per address per minute, ten per address per day, and forty per direct peer IP per hour. Verification attempts have separate five-minute limits per address and per peer. The transport does not trust forwarded IP headers. Behind a proxy, clients share its peer limit; externally facing deployments need an appropriate rate-limit design at the ingress. A failed mail delivery invalidates the pending challenge. Delivery failures are logged by exception class without recipients or codes. Repeating a request after its cooldown recovers a lost email.

The access JWT has a one-hour maximum lifetime and an expiration field used by the desktop refresh scheduler. Only the digest of an actively issued, unexpired token resolves to a chat identity. A refresh credential expires 30 days from the original login and can be used once per rotation. If a client loses a successful refresh response before persisting the new credentials, it signs in again. Rotation also invalidates the prior access token. WebSocket streams recheck their bearer during use, including during idle periods. A server restart preserves valid login sessions while invalidating pending codes. Run a single application process per database when using email login.

The administrator can invalidate all current device sessions, pending codes, signup tickets for the enrolled address, and the legacy alpha-1 bootstrap key for an actor:

```sh
python server.py --db ./local-state/chat.sqlite revoke-sessions ACTOR_ID
```

The account may sign in again using its enrolled mailbox. Legacy `init-user` creates a separate, actor-scoped bootstrap key for CLI integrations. Existing keys retain their previous lifetime until revoked; new email enrollments do not create this key.

This implementation covers one personal identity per verified email. Public signup remains off by default; enabling it requires an operator-controlled SMTP deployment, ingress abuse protection and an appropriate enrollment policy. Organization SSO, social providers, SMS, account switching, profile editing, central OIDC discovery/JWKS, and account recovery are separate contracts. Token signatures and credential storage belong to this single self-hosted service.

## Source contracts

- [Public provider discovery and email verification requests](https://github.com/makecindy/cindy/blob/v0.1.150/packages/auth-client/src/client.ts#L227-L332)
- [Provider, login result and membership schemas](https://github.com/makecindy/cindy/blob/v0.1.150/packages/auth-client/src/types.ts)
- [Token refresh and current user requests](https://github.com/makecindy/cindy/blob/v0.1.150/packages/auth-client/src/client.ts#L517-L595)
- [Logout request](https://github.com/makecindy/cindy/blob/v0.1.150/packages/auth-client/src/client.ts#L713-L722)

The desktop-approved QR flow uses the same personal identity and an independent mobile session. [Self-hosted QR login and acceptance](QR-LOGIN.zh-CN.md)

### Signup verification

`python -m unittest discover -s selfhost/chat -p test_signup.py -v` from the repository root exercises consent, expiry, existing-database migration, legacy-client compatibility and HTTP-level device binding, single use, refresh/logout and account isolation with isolated test identities and an injected mailbox. This is backend contract evidence, not a fresh native desktop or Android acceptance.

### Credentials across a restart and a fresh verification

A sign-in is stored in the database, not in the process: the access token's digest, its expiry, the refresh credential and the device it belongs to all survive a service restart. Starting a new process over the same database therefore keeps a signed-in client signed in, while pending email codes are discarded (they are keyed to an in-memory secret).

The pinned `@cindy/auth-client` v0.1.150 was run against two successive server processes over one database, 17 real requests, with codes delivered only through a loopback SMTP receiver:

1. The desktop client requested a code and verified it; `/api/me` and the chat `/v1/me` both named the same actor.
2. The service process was stopped and started again on the same database and port. The stored access token still worked on `/api/me` and `/v1/me`, with no new code and no new sign-in.
3. `refresh` rotated the pair for the same membership; the retired refresh credential was refused afterwards, and the new access token worked.
4. `logout` ended that sign-in: `/api/me`, `/v1/me` and `refresh` all answered `401`.
5. After the one-code-per-address-per-minute cooldown, the same address requested a new code and verified it; the membership and chat actor were the same account, not a new one.

This is the server side of "stored credentials reload and a lapsed sign-in re-verifies without losing the account". The client's own credential store is an operating-system keychain, which this loopback service does not run; account recovery for a lost mailbox (a second address, a recovery key) is not implemented, and no graphical client was driven.

Rerun from the repository root with `python selfhost/tests/upstream_credential_recovery.py --upstream <v0.1.150 source> --node <node> --esbuild <esbuild> --zod <zod@4.3.6>`. The fixture installs `aiosmtpd==1.4.6` and uses a real service restart; the scenario waits out the real one-minute code limit before re-verifying.

### Client credential store across a client restart (2026-12-04)

The keychain side of the same statement was exercised with the Host's production
safeStorage boundary and the unmodified `@cindy/auth-client` v0.1.150. A fresh
GNOME Keyring login collection was created in a private D-Bus session with a
temporary `XDG_DATA_HOME`; the account and all traffic were synthetic. Every
client phase ran as a new Node process, so the reload is a real client restart,
and the service was also stopped and started again on the same SQLite database.

| Step | Observed |
| --- | --- |
| Sign in with a one-time code | The session was stored through the keyring-backed boundary as Desktop `safeStorage` `v11` ciphertext with mode 600; `/api/me` and the chat `/v1/me` named the same actor. |
| New client process; service restarted | The client adopted the stored record, renewed it against the restarted service with a rotated refresh credential, and named the same account. |
| Service revokes the sign-in | Refreshing the stored credential returned a definitive `401`. |
| Same address verified again after the real one-minute cooldown | The same membership and chat actor returned; no second account was created. |
| Another client process | The re-verified record loaded and refreshed again. |
| Keyring entry unavailable | The store refused with `CREDENTIAL_STORE_UNAVAILABLE`; it did not fall back to plaintext. |

The five client phases made 14 authentication and chat requests. The evidence is
recorded in [the machine-readable result](../tests/client-credential-restart-20261204.json).

This exercises the Host's adapter over the Desktop safeStorage layout, not the
Electron GUI or its `safeStorage` call; macOS Keychain and Windows DPAPI are not
covered, the credential-health escalation state machine was not driven, and
account recovery for a lost mailbox, organization SSO and account switching
remain outside this service. Run from the repository root:

```sh
python selfhost/tests/client_credential_restart.py --upstream . \
  --esbuild <esbuild> --zod <zod@4.3.6> [--secret-tool <secret-tool>]
```

The fixture needs `dbus-run-session`, `gnome-keyring-daemon`, `libsecret-tools`
(`secret-tool`) and `aiosmtpd==1.4.6`; it starts its own private bus and keyring
and waits out the one-minute code limit before re-verifying.
