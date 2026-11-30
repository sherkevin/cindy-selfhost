# Offline Shift Handoff Board — Specification

## Purpose
A static, fully offline board that lets the support team hand work between shifts. No network, no build step; it must open from disk and work in any modern browser.

## Shifts
The board uses exactly three shift labels, written exactly as:

- `Morning`
- `Evening`
- `On-call`

## What a colleague needs at each handoff

### Morning
- What happened overnight: unresolved incidents, escalations and their current status.
- Open tickets that need a first action today, in priority order.
- Anything scheduled or promised for today (customer callbacks, maintenance windows).
- Known risks, blockers and the person or team to contact for each.

### Evening
- What was completed during the day and what still needs action before the next morning.
- Tickets waiting on a customer reply, with the last contact time.
- Remaining coverage gaps and any follow-ups that must not be dropped.
- A short summary the evening owner can act on without re-reading every ticket.

### On-call
- The current critical and high-priority items, with severity and latest update.
- Current system status, active alerts and known workarounds.
- Escalation contacts, ownership and backup coverage.
- Exact next steps if an issue worsens, and the handover time back to the next shift.

## Content rules
- Each handoff entry keeps the same fields: shift, priority, owner, summary, status/next action, and time last updated.
- Entries are concise (one short paragraph each) and readable without context from the previous shift.
- Status values are limited to `Open`, `In progress`, `Blocked`, and `Done`.
- The board works completely offline with no external assets, fonts, scripts or network calls.

## Responsive requirement
The board must be responsive: it must adapt cleanly from large desktop screens down to small mobile widths, keep shift sections readable and in order (`Morning`, `Evening`, `On-call`), and remain usable with touch and keyboard input.

## Out of scope
Accounts, live sync, notifications and server-side storage.
