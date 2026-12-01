# Self-hosted group chat

This development service implements a subset of the network contract used by the open-source Cindy clients. It persists its own actors, groups, text messages, read positions, operation receipts, and replayable events in SQLite. It binds to the loopback interface. All accounts, credentials and data are local to this service.

## Run

For normal interactive sign-in, enroll an email address and configure your SMTP relay using [the personal login guide](AUTH.md). The commands below create the original scoped key for a local CLI integration.

Use Python 3.11 or later. From this directory, install the dependency in a virtual environment and initialize an account. Use a database path outside the repository for persistent use.

```sh
python -m pip install -r requirements.txt
python server.py --db ./local-state/chat.sqlite init-user "Test owner"
python server.py --db ./local-state/chat.sqlite serve --port 3018
```

`init-user` prints the new `actorId` and a generated `token` once. Keep the token private. The server stores its digest. Requests use `Authorization: Bearer TOKEN`. An account may also supply `X-Chat-Actor` to act as a bot it owns. A second client using the same account sees the same groups and messages.

## Chat routes

The base URL is `http://127.0.0.1:3018`. Each route below includes its complete path. The clients append `/v1` to their configured origin. Their distributable desktop build requires HTTPS. Local test credentials belong to this service. The shipping Cindy login does not issue them.

| Method and path | Implemented behavior |
| --- | --- |
| GET /v1/me | Current human actor and supported capability flags |
| GET, POST /v1/actors | List owned actors and register a bot by external identifier |
| PATCH /v1/actors/{id} | Move an owned companion's main computer by compare-and-set, or retire it with `disabled`. A stale `expectedHomeDeviceId` answers 409 `HOME_DEVICE_CONFLICT` with `error.details.homeDeviceId`; a first claim may only name the device `/me` reports for this sign-in |
| GET, POST /v1/conversations | List joined groups or create a group with up to six owned bots |
| POST /v1/conversations/{id}/transfer | Transfer an ordinary group to a joined human, by its current human owner. |
| GET, POST /v1/conversations/{id}/members | Inspect membership, invite or remove an owned bot, or leave as that bot |
| POST /v1/conversations/{id}/nickname | A member's own name and picture in this group; an omitted field stays as it was, and `null` or a blank name returns the account identity |
| POST /v1/conversations/{id}/bot-access | The companion's owner sets how far it may go in this group (`none`, `chat`, `tools`) against the revision the caller saw; `none` cancels what it still has queued or running here |
| GET, POST /v1/conversations/{id}/mask | A person's own stand-in in this group: the saved settings, who it is, and whether it answers now; `save` writes against the revision the caller saw, `resume`/`stop`/`participate` change only whether it answers |
| GET /v1/conversations/{id}/mentions | That person's mention inbox, `scope=personal-unread` or `personal-history`, newest first, each question paired with the stand-in answer it received |
| POST /v1/conversations/{id}/mentions/read | Confirms named mentions as seen, for that person only, without moving the ordinary read position |
| PATCH /v1/conversations/{id} | Owner/admin updates name, topic, description, the reply mode (`all` or `mentioned`), archives/restores, and configures invitation policy when the invitation service is enabled; revision and operation ID required. |
| GET /v1/conversations/{id}/snapshot | Group metadata, members, main timeline, read positions and synchronization cursor |
| POST /v1/conversations/{id}/messages | Post text with explicit member mentions and optional thread root |
| GET /v1/conversations/{id}/messages | Newest-first pages, with `limit`, exclusive `before`, `threadRootId`, or `all=true` |
| GET /v1/conversations/{id}/messages/{messageId} | Read one message within its group |
| POST /v1/conversations/{id}/messages/{messageId}/continue | Release a request sent with `deferExecution` so it wakes its companions, once; `automatic` marks the release that follows the host's own planning decision |
| POST /v1/conversations/{id}/messages/{messageId}/cancel-planning | Stop a held request from being arranged or answered later; the message stays, and repeated calls succeed |
| POST /v1/conversations/{id}/read | Monotonic per-reader position for the main timeline or a thread; a thread body may also carry `following` to follow or unfollow it without moving that position |
| GET /v1/changes | Replay one authorized actor or conversation scope after a cursor |
| GET /v1/ws | WebSocket authentication, scoped subscriptions, changes and replay |
| POST /v1/executions/availability | Check pending work for owned bots in a single request with `botIds` |
| POST /v1/executions/claim | Claim a text job as an owned bot with `X-Chat-Actor`, an `executorId` and an `operationId` |
| POST /v1/conversations/{id}/executions/{work} | Renew, complete, fail or cancel the current lease using its executor and epoch |
| POST /v1/conversations/{id}/executions/{work}/control | The companion's owner stops one named run (`?runEpoch=`): a queued turn is cancelled at once, a running one becomes `stopping` and a late answer is refused |
| GET /v1/conversations/{id}/executions | List up to 100 executions. Running, stopping and queued entries have priority |
| GET, POST /v1/conversations/{id}/plans | Read the group's open plans (or named `ids`) and open a work plan from a request message with up to six ordered `{botId, task}` steps |
| POST /v1/conversations/{id}/plans/{planId} | Start, continue, retry, reassign, remove, dismiss or stop a plan against `expectedRevision` |
| POST /v1/conversations/{id}/plans/{planId}/messages | Add an unaddressed message to the step the plan is working on: context mid-turn, or a rework while waiting |

### Stopping one running turn

The pinned desktop and mobile clients stop a companion with `POST /v1/conversations/{id}/executions/{work}/control?runEpoch=N` and `{operationId, action: "stop"}`. `runEpoch` names the run the caller saw: a queued execution's next run is `epoch + 1`, a running one's current run is its `epoch` (the clients compute this with `botGroupStopRunEpoch`). A stop aimed at a run that has since been replaced answers `409 RUN_EPOCH_CONFLICT` with the current number in `error.details.runEpoch`, so a takeover is never stopped by a stale click.

Only the companion's owner may stop it; group roles confer no control over another account's companion, and the request must come from the person, not the companion's `X-Chat-Actor`. A queued turn becomes `cancelled` and is never claimed. A running turn becomes `stopping`: its next heartbeat answers `{"stopping": true}` and does not extend the lease, a finished answer is refused with `409 EXECUTION_STOPPING` so nothing half-done reaches the group, and the runner's `cancel` or `fail` settles it. If the runner has gone away, the lease ends within 90 seconds and the next read or claim settles the row as `cancelled`, freeing the lane for the companion's next turn. Archive, dissolution and grant withdrawal also cancel `stopping` rows. [Stopping one run](STOP-CONTROL.zh-CN.md)

Run `python -m unittest -v test_work_control`, and the pinned client scenario with `python selfhost/tests/upstream_stop_control.py --upstream <v0.1.150 source> --node <node> --esbuild <esbuild>`. The tests use actual HTTP and SQLite with synthetic accounts and a synthetic executor; native screens and a real model were not run.

### Group plans

A group plan divides one request into an ordered set of steps, each served by one companion. The plan is opened on an existing request message: `POST /v1/conversations/{id}/plans` takes the request text and 1–6 `{botId, task}` steps. The desktop sends that request first with `deferExecution: true`, so it is stored and shown but wakes nobody; opening the plan, or `POST .../messages/{id}/continue`, releases it exactly once, and a request still held after two minutes is released as an ordinary message by the next request (the delay the pinned server applied). A group holds one unfinished plan: a new request may replace its own unstarted card (`superseded`), anything else answers `409 PLAN_OPEN`. The message gains a `cindy.plan` card that the pinned desktop and mobile clients render and link to the plan; the card's fallback lists the steps. Starting a step queues an ordinary execution tagged with `plan_id` and `plan_step`, so the same runner, 90-second lease and stop rules apply. When the runner completes the step, its answer is posted and the plan waits; a failure or cancellation waits for a retry. Only the creator may stop a plan; the creator or an owner/admin member may perform the other actions. Every action carries `expectedRevision`, and a stale value answers `409 REVISION_CONFLICT` with the current number. An unaddressed message the requester adds while the plan runs or waits may be sent to `POST .../plans/{planId}/messages` (the desktop does so only in groups whose reply mode wakes unaddressed messages, which is the `all` default): it stays in the timeline but wakes nobody, and the plan lists it in `note_message_ids` so the step's context includes it. A note added mid-turn keeps the answer and runs the same step once more; a note added while waiting starts a rework of the step that just finished. [Group plans](PLANS.zh-CN.md)

Run `python -m unittest -v test_plans`, and the pinned client scenario with `python selfhost/tests/upstream_plans.py --upstream <v0.1.150 source> --workspace <data3 path> --esbuild <esbuild>`.

### Group discussion parity

`GET /v1/me` declares `capabilities.groupDiscussionParity: 1`, so a pinned desktop sends the optional discussion fields and cancels a replaced arrangement instead of leaving it to the two-minute fallback. A group message may carry `mentionsAll` (the sender also addressed every companion) and `planningMode` (`explicit` when the user asked for an arrangement, `auto` when the host judged one); `continue` may carry `automatic: true` for the release that follows a "no plan" decision. This server runs no planner of its own, so both hints are validated; dispatch follows the `mentions` list plus the room's reply mode. `POST .../messages/{id}/cancel-planning` with `{operationId, failed}` keeps the message in the timeline and stops it from opening a plan, waking companions, or falling back after two minutes; if the fallback already queued an ordinary turn, that turn is cancelled unless it has started. A request a plan already owns is left to the plan's own stop action. Cancelling is idempotent, and cancelling a message that was never held answers success, because the desktop retries the call until it lands. Only the message's author, or a group owner/admin, may cancel it. [Discussion parity](DISCUSSION-PARITY.zh-CN.md)

Run `python -m unittest -v test_discussion_parity`. The desktop path is covered by the fixed client's source contract and these backend tests; the desktop itself and a real planner were not run.

### Reply modes

A group's `response_mode` decides who answers a message that names nobody. `all` ("everyone may answer", the product default for a new group) opens a discussion round: every companion answers the opening message in parallel, then from the second circle on they take turns in join order, up to three circles and ten companion messages per round, ending early when a circle says nothing. `mentioned` leaves an unaddressed message silent. A topic does not change that fan-out by default: this server does not declare `groupSingleSpeaker`, so §4.1 applies and an unaddressed topic reply also opens a round. Starting the service with `AINDY_SINGLE_SPEAKER=1` declares the capability and switches every group to the §4.0 turn-taking queue instead — see [Single speaker queue](#single-speaker-queue). Explicit mentions always win and are answered in the order they were named, one at a time. A companion's own unaddressed answer never fans out again — the round scheduler carries it, and only its explicit mentions outside the round hand work on — so a reply cannot start another round by itself. A new message from a person supersedes the round in progress: its queued turns are withdrawn and a running one is told to stop, so the group answers the newer question instead. `POST /v1/conversations/{id}/messages/{messageId}/continue` re-runs a finished round with the same companions in the same order; only a person can start it, a request while that round still runs changes nothing, and a delayed `automatic` release never reopens one. A held request released by `continue` (or by the two-minute fallback) follows the same rule, and a plan note stays with its step instead of waking the room. `PATCH /v1/conversations/{id}` accepts `responseMode`; an older database gains the setting on open. Direct rooms report `mentioned` and refuse the change. `speakingMode` still accepts only `auto`: `sequential` is refused rather than stored as if it worked. [Reply modes](RESPONSE-MODES.zh-CN.md) · [Discussion rounds](DISCUSSION-ROUNDS.zh-CN.md)

Run `python -m unittest -v test_response_modes test_discussion_rounds`.

### Single speaker queue

Starting the server with `AINDY_SINGLE_SPEAKER=1` makes `GET /v1/me` declare `capabilities.groupSingleSpeaker: 1`, and all groups follow §4.0: one companion speaks at a time. Naming one companion answers with one ordinary turn; naming several opens a `kind: "talk"` card whose steps follow the mention order (`all` groups use member order when nobody is named). The server advances the first five turns by itself; from the sixth on the card waits for the client's `continue` action. The pinned desktop and mobile clients render the card from `GET /v1/conversations/{id}/plans` and need no local queue logic. A talk card also declares `supportsPendingSkip`: the clients can skip the queued head or a later pending step, and the server re-checks the card revision, that the step is still pending (or still `queued` for the head), and that the caller owns that step's companion; skipped steps are never dispatched, the remaining steps keep their order, and skipping the last pending step on a waiting card closes it. A completed turn with no posted message reports `resultMessageId: null`, which the clients show as a skipped turn (`NO_REPLY`). A new qualifying message replaces a queue that was waiting for `继续`; while a turn is running, an unaddressed message from the organizer or an admin in an `all` group is recorded as a note on that turn and does not open a second card, and other qualifying messages wake companions one by one without a card. A topic never opens a queue. `mentioned` groups stay silent for messages that name nobody. [Single speaker queue](SINGLE-SPEAKER.zh-CN.md)

Run `AINDY_SINGLE_SPEAKER=1 python -m unittest -v test_single_speaker test_owned_queue_skip`.

### The group's own Cindy

Starting the server with `AINDY_GROUP_ASSISTANT=1` makes `GET /v1/me` declare `capabilities.groupAssistant: 1` and a `groupAssistantActorId`; new groups then carry one public bot named Cindy that belongs to no account, while groups created before the upgrade stay off until a manager enables the switch. An unaddressed `all` message is answered by that Cindy alone, `mentioned` groups stay quiet until Cindy is named, and @-mentioning a companion still reaches the companion. Managers can switch it off per group with the same `assistant` PATCH; off removes the member and cancels its unfinished turns, on restores the same identity. Only the member whose request opened a turn may stop it or claim it: the server returns an assistant execution only to its `requested_by` account and rejects the assistant actor on every other write. This first slice declares no `groupAssistantDevice`, so the deployment flag is off by default and a deployment that enables it must run Cindy's turns with a controlled executor. [Group Cindy](GROUP-ASSISTANT.zh-CN.md)

Run `AINDY_GROUP_ASSISTANT=1 python -m unittest -v test_group_assistant`.

The worker is responsible for polling, renewing its 90-second lease and acting within the service's chat-only scope. A completion can post text and name another member in the same room. The server commits the result, the completed job and any new handoff together. Distinct rooms and topic roots can progress in parallel. Build and test a real harness integration before relying on unattended model runs.

Group creation accepts `{"operationId":"create-1","kind":"group","name":"Engineering","participants":[]}`. Send a message using `{"operationId":"msg-1","content":[{"type":"text","text":"Hello"}],"mentions":[]}`. Reusing an operation ID with the same actor, route and body returns the original response. Changing the body under that key returns HTTP 409. Operations and their receipts commit in the same transaction.

On the WebSocket, send `{"type":"auth","token":"TOKEN"}`. After the `ready` frame, subscribe using `{"type":"subscribe","scope":"conversation:GROUP_ID","after":"CURSOR"}` with the cursor from the snapshot or last applied batch. A `changes` frame carries `scope`, `cursor` and `changes`. The account's list scope is `actor:ACTOR_ID`. Only known authorized scopes can be subscribed to. The server rechecks membership while streaming.

This chat layer covers same-account groups, text, reactions and optional attachments backed by operator-owned versioned S3 storage. Public invite consent, rich cards, message editing, direct chats, push and account recovery have separate acceptance items. [Attachment setup and test results](MEDIA.zh-CN.md). It is a loopback development component. Deploying it on a public network also requires production identity, TLS, operational controls and an independent security review.

## Verification

```sh
python -m unittest discover -s . -p test_contract.py -v
```

The tests use isolated temporary databases, ephemeral ports, synthetic identities, HTTP requests and two WebSocket connections. They cover membership and actor ownership, separate group and thread history, deterministic retries, concurrent submissions, database reopen, two-client change delivery, offline replay, read positions, pagination, and rejection of unsupported content.

The contract was derived from the published clients. The group-create request, versioned path and bearer convention are present in both v0.1.148 and v0.1.150. Latest-release line references are linked below.

- [Desktop request transport and endpoint restrictions](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/src/main/maker-ipc/chatServer.ts#L921-L950)
- [Group creation and participant IDs](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/src/main/maker-ipc/chatServer.ts#L5353-L5362)
- [Desktop events and replay subscriptions](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/src/main/maker-ipc/chatServer.ts#L1555-L1601)
- [Mobile text send shape](https://github.com/makecindy/cindy/blob/v0.1.150/apps/mobile/src/chat/chatServerClient.ts#L1815-L1862)
- [Shared history cursor and changes contract](https://github.com/makecindy/cindy/blob/v0.1.150/packages/maker-shared/src/chatHistory.ts#L342-L363)
- [v0.1.148 desktop implementation](https://github.com/makecindy/cindy/blob/v0.1.148/apps/desktop/src/main/maker-ipc/chatServer.ts)

### Group settings and archive lifecycle

The native v0.1.150 `PATCH /v1/conversations/{id}` accepts `operationId`, `expectedRevision`, `name`, `topic`, `description`, `archived`, `responseMode`, and (when the share service is enabled) `allowMemberInvites`. Both reply modes are implemented; a `speakingMode` other than `auto` and unknown settings fail explicitly. Only current owners/admins may mutate group settings, and direct rooms are excluded. Archive retains members, history and the room in the list. It cancels queued/running executions in this room, pauses an active milestone plan, retires this room’s recruited worker slots and denies new messages, reactions, attachment writes and invitations. Restore permits new work and explicit milestone resume; cancelled executions do not restart.

`python -m unittest -v test_group_management` from this directory covers actual HTTP changes, stale revisions, idempotency, denied actors, durable archive, isolated rooms, stale executions, milestone pause/resume, and optional invitation policy with `requirements-invitations.txt`. Desktop/mobile UI behavior and complete group controls remain separate acceptance gates.

### Group member administration

All joined humans can add or remove their own companions, independently of the optional invitation-link permission. Live owners and admins may change other non-owner member roles and remove members; only a human owner can transfer an ordinary group to a joined human. The previous owner becomes a regular member. A human leaving or being removed takes their companions out of that group, cancels affected group work and invalidates their invitation links. Companions and their work in other groups are retained. Project-managed groups preserve their approved bot roster, project owner and required leader until a dedicated project migration is implemented. Ordinary group operations cannot grant control-plane credentials. Ban/unban, permanent dissolution and personal list removal use the routes described below. Native UI acceptance remains separate work.

`python -m unittest -v test_group_members` validates the real HTTP member and transfer endpoints with synthetic accounts and isolated databases; install requirements-invitations.txt for the invitation-revocation case.

### Permanent group dissolution and personal list state

The native `POST /v1/conversations/{id}/dissolve` is owner-only, uses the current room revision and a unique operation ID, and returns the authoritative dissolution timestamp and actor. It preserves existing authorized history, permanently stops affected executions and project milestones, invalidates room invitations, and makes the room read-only. Archive restoration cannot undo dissolution. Other rooms are not affected.

`GET /v1/conversation-list-state` lists only the requesting human account's state. `POST /v1/conversations/{id}/list-state` updates that account's own list visibility using an expected revision; it also works for former members without restoring any history or execution permissions. It neither removes membership nor stops work, and emits an account-scoped change for other devices. Older membership records are migrated from the service's authoritative membership events. Neither route applies to companion direct rooms. The matching capabilities are advertised by `/v1/me`.

Run `python -m unittest -v test_group_lifecycle` with the normal test requirements (including `requirements-invitations.txt` for invitation tests). The pinned upstream mobile client operation chain is available via `python selfhost/tests/upstream_sync.py --upstream <pinned-source-checkout> --scenario lifecycle` from the repository root. These tests exercise real local HTTP/SQLite and the unmodified client protocol; native graphical acceptance is separate.

### Group moderation: ban and unban

The pinned desktop client v0.1.150 sends `POST /v1/conversations/{id}/members` with `action: "ban"` or `"unban"`, `actorId` and `operationId`. Only a current group owner or administrator can use these operations, and the owner cannot be banned. Direct conversations and the required project leader are protected. A ban is stored separately from active membership. A banned actor loses room history, pending/running work and invitation access immediately. Banning a human also removes that human's joined companions and cancels their room-specific work; their private history and other groups are unaffected. Banning a companion prevents its owner from re-inviting it, without banning the human. Unban clears the ban without restoring roles, membership, old links or cancelled work; the human must accept a valid invitation again and separately re-invite companions. The room snapshot and member endpoint return the explicit `banned` state, while invitation summaries contain only current joined members.

Run `python -m unittest -v test_group_bans` with `requirements-invitations.txt`. The tests use actual HTTP and SQLite with disposable identities. The test harness follows the desktop client's documented wire action; it does not claim the desktop UI or actual model has been run.

### Companion main computer

The pinned desktop client registers which computer runs each companion with `PATCH /v1/actors/{id}`. The request always quotes the value the caller last saw in `expectedHomeDeviceId`; the server applies the write only when that still matches, so two computers racing for the same companion produce exactly one winner and the loser receives `409 HOME_DEVICE_CONFLICT` with `error.details.homeDeviceId` naming the winner. The same comparison carries `disabled: true` when a computer retires its copy, so a copy on a computer that has since lost the companion cannot retire the real one. A retired companion answers `403 ACTOR_DISABLED` to any write made under its actor ID. `homeDeviceId` and `disabled` appear on `/me` and `/actors`. Older databases gain both columns in place on startup.

`GET /v1/me` names the device this sign-in came from as `deviceId`, and advertises `companionHome: true`, the boolean the desktop client requires before it registers homes. A first claim (`expectedHomeDeviceId: null`) is a computer taking the companion it runs, so it may only name that signed-in device; naming another computer answers `403 HOME_DEVICE_MISMATCH` and changes nothing. A later move quotes the current home and may name another device, and releasing a home to `null` is unrestricted. An account key made by `init-user` has no session device, so `/me` reports `null`, the client keeps the feature off, and a first claim under that key keeps the earlier unrestricted behaviour. The server still cannot prove a device is the physical machine its id claims; trusted pairing is device-link work, and profile snapshots, capability migration and scheduled work on the home computer are not implemented. [Companion main computer](COMPANION-HOME.zh-CN.md)

Run `python -m unittest -v test_companion_home` with `requirements-invitations.txt`, and the pinned desktop scenario with `python selfhost/tests/upstream_companion_home.py --upstream <v0.1.150 source> --node <node> --esbuild <esbuild>`. The tests use actual HTTP and SQLite with disposable identities; the pinned client runs its own `registerCompanionHomes`, but the GUI, device pairing and real models were not run.

### One companion, different grants per group

Each group decides separately how far one companion may go, and only its owner decides that. `chat` is the default and allows replies; `tools` also allows tools; `none` means the companion is not used in that group. The write is `POST /v1/conversations/{id}/bot-access` with `{operationId, actorId, access, expectedRevision}`; a stale revision answers `409 REVISION_CONFLICT` instead of overwriting a newer choice. Withdrawing a grant cancels whatever that companion still has queued or running in the group, and a retried mention still posts the message but queues nothing. Execution views report `access_mode` and `access_revision`.

The chat and tools levels are stored and reported, not enforced today: this executor only replies with text, so it has no tool to withhold. [Per-group grants](GROUP-ACCESS.zh-CN.md)

### One person's own companion answers for them

A person may bind one of their own companions to a group. When someone mentions that person, the companion answers in their place: the message is written by the companion, carries `maskAttribution` naming both the person and the companion, and the companion never joins the member list. The stand-in runs as the person (`access_mode` is `owner`), so a request that reaches them grants nothing to whoever asked.

`GET /v1/conversations/{id}/mask` returns the saved settings, the revision, the person's own companions, and whether the stand-in answers right now (`unbound`, `off`, `paused`, `waiting` or `enabled`). `POST` with `{operationId, type: "save", expectedRevision, settings}` writes the settings against the revision the caller saw; `resume`, `stop` and `participate` change only whether it answers. With `trigger: "always"` it keeps answering while the person is present; with `scheduled` it answers inside its daily window only, and with `manual` only after `resume`. In the scheduled and manual modes the person writing in the group takes it back: queued and running stand-in turns are cancelled, and the schedule clears the pause at its next window. A digest report is not issued by this server; the request is refused rather than pretending.

The person's mention inbox is `GET /v1/conversations/{id}/mentions` with `limit` and an exclusive `before` cursor, `scope=personal-unread` (default) or `personal-history`. Each entry is the question, paired with the stand-in answer when one exists. `POST /v1/conversations/{id}/mentions/read` confirms named mentions for that person alone; it never moves the ordinary read position, and neither opening the inbox nor an answer confirms anything. A broadcast `@everyone` is not a personal mention. [Personal stand-in](PERSONAL-MASK.zh-CN.md)

Run `python -m unittest -v test_personal_mask`, and the pinned client scenario with `python selfhost/tests/upstream_mention_inbox.py --upstream <v0.1.150 source> --node <node> --esbuild <esbuild>`.

### A member's own name and picture in one group

A group is not the account. `POST /v1/conversations/{id}/nickname` with `{operationId, actorId, nickname}` sets how that person is shown in this group, and `{operationId, actorId, avatar}` sets this group's picture; fields that are not sent keep their current value. A blank or `null` name and a `null` avatar return the account identity. Only the person themselves, or the owner of one of their own companions, may write it, and only for a joined member of a group their account can reach. Direct conversations take no group name.

The member list and snapshot report `name` (this group's name, otherwise the account name), `displayName` (always the account name), `nickname`, `avatar` (the account picture) and `groupAvatar` (this group's picture, which the clients prefer). Message bodies keep the account name they were written with; clients show the current roster name, so renaming never rewrites history and never changes the attribution of an answer a stand-in already gave. A personal deployment reports no organization or department fields, matching the clients' rule that a personal view carries none. The clients advertise the picture entry through `groupMemberAvatar: 1`. [Member card](MEMBER-CARD.zh-CN.md)

Run `python -m unittest -v test_member_cards`, and the pinned client scenario with `python selfhost/tests/upstream_member_card.py --upstream <v0.1.150 source> --node <node> --esbuild <esbuild>`.

Run `python -m unittest -v test_bot_access`, and the pinned client scenario with `python selfhost/tests/upstream_bot_access.py --upstream <v0.1.150 source> --node <node> --esbuild <esbuild>`.
