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
