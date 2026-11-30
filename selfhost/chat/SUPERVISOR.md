# Out-of-room project management

This self-hosted extension gives an external project manager a restricted HTTP API. The manager can create a group, read its entire conversation, assign work to any current member, inspect progress and record a review. Each credential belongs to one project. The manager has no chat login or membership and does not need to stay connected after dispatch.

## Local administration

Install the same dependencies as the chat service. Use the private database path already configured for that service. Start with a human chat owner's actor ID and the IDs of that owner's registered bots. A manager can select from the bots approved for its project. Give each bot its intended role name at registration.

```sh
python supervisor.py --db /private/chat.sqlite init-project OWNER_ACTOR_ID "Engineering" --bot CODEX_ACTOR_ID --bot REVIEWER_ACTOR_ID
python supervisor.py --db /private/chat.sqlite grant PROJECT_ID "Cloud project lead" --role manager --days 7 --token-file /private/project-manager.token
python supervisor.py --db /private/chat.sqlite allow-bot PROJECT_ID DESIGNER_ACTOR_ID
python supervisor.py --db /private/chat.sqlite allow-reviewer PROJECT_ID EMAIL_ENROLLED_REVIEWER_ACTOR_ID
python supervisor.py --db /private/chat.sqlite revoke PROJECT_ID GRANT_ID
python supervisor.py --db /private/chat.sqlite remove-reviewer PROJECT_ID EMAIL_ENROLLED_REVIEWER_ACTOR_ID
```

Use a directory readable only by the intended administrator or client. On Windows configure the directory ACL for that account before issuing the credential. The grant command creates a new file, refuses to overwrite existing paths and prints only the grant ID, project ID and deadline. It stores a hash of the credential. A project can have multiple independently revocable credentials. The allowed lifetime is 1 to 90 days. The service listens on loopback by default. Keep external TLS and client credentials in your own deployment or connector.

| Identity | Allowed actions |
| --- | --- |
| Manager service credential | Project catalog, group creation, all project reads, assignment and service-attributed reviews |
| Reader service credential | Project catalog, groups, transcript, execution and review history |
| Reviewer service credential | Project reads and service-attributed reviews |
| Email-authenticated, locally approved human reviewer | Project reads and a human-attributed review for a room of which they are not a member |
| Human assigned a manual task | Can resolve their own task using their personal access token while a current member |

The account that owns the bot runners is a group member to support normal Cindy clients. This account is distinct from the manager credential. A service review is always marked `service`, including when it uses a human-looking display name. Human review attribution requires a separately enrolled person's login and a local authorization. The server verifies that identity, not who physically operates the mailbox.

## API

All routes below start with `/selfhost/v1/projects/PROJECT_ID`. Use an Authorization bearer header. Every POST requires a unique `operationId`; safely retry an identical request with the same ID. A changed request using the same ID returns 409. Requests cannot set the sender or issue runner or shell commands.

| Route | Action |
| --- | --- |
| GET /actors | List project-approved bots with IDs and names |
| GET /rooms | Page through the project's groups |
| POST /rooms | Create a group with `name`, `memberIds` and `leaderId`. Include the leader in the member list. |
| GET /rooms/R | Group details and current members |
| GET /rooms/R/messages | Chronological transcript across main conversation and threads |
| POST /rooms/R/tasks | Assign a text instruction using `targetId`, `text` and optional `threadRootId` |
| GET /rooms/R/tasks | Page through tasks dispatched by the external manager |
| GET /rooms/R/executions | Page through all group agent work, including member-to-member handoffs |
| GET /rooms/R/tasks/T | Read one external task or group execution by ID |
| POST /rooms/R/tasks/T/resolve | Manual assignee reports `status` as `completed` or `failed` |
| POST /rooms/R/tasks/T/reviews | Append `decision`, `note` and optional `evidenceMessageId` from this room |
| GET /rooms/R/tasks/T/reviews | Read dated review records and their author identities |

Page endpoints accept `limit` (1 to 100, default 50) and `after` (initially 0). Continue with the returned `after` while `hasMore` is true. Save cursors to resume polling for new messages. Refresh tasks by ID to see changes to previously listed entries. Full transcripts include both the thread roots and replies.

A newly created room has a dedicated project mapping. Existing personal rooms and other projects' rooms never appear through this API. The chat account can participate in ordinary unrelated groups without granting its manager access to them. The owner and up to six approved bots can join a newly created group. `leaderId` records the intended coordinator. Configuring that bot's actual Codex runtime, machine and project instructions is a separate step.

The group receives a visible instruction with the fixed service author **External project dispatch** and a mention of the named assignee. The service author has no login and is absent from the member list. The task record separately identifies the issuing manager credential. A bot target enters the same durable queue that normal group mentions use. A human target receives the instruction and a manual task. The external manager never claims work on an agent's behalf.

Reviews are append-only through the API. Supported decisions are `accepted`, `needs_changes` and `rejected`. Acceptance requires a completed task. A review does not change an execution's own reported state. To request more work, dispatch a new task in the same thread and reference the review or previous result in its text.

An optional local MCP adapter exposes these operations to a project manager. Its test disconnects the manager, completes a job over the ordinary HTTP worker interface, reconnects and records a review. Connecting a public ChatGPT workspace still requires a reachable, authorized service. [MCP installation and evidence](../supervisor-mcp/README.zh-CN.md)

## Reproduce

```sh
python -m unittest discover -s . -p "test*.py" -v
```

The isolated tests exercise retries, restart, scoped authorization, grant revocation, a real HTTP worker claim and completion after dispatch, threaded history and independent review. They create their own temporary databases. No model, external account or production group is involved.
