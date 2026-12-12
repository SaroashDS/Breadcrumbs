# VS Code workspace context: protocol proposal

Status: proposal, not implemented. This document answers the first half of
[#4](https://github.com/SaroashDS/Breadcrumbs/issues/4): what a minimal opt-in
workspace report would carry and how it would live, so the payload and
lifecycle can be agreed before any extension code exists.

## What this does and does not solve

The foreground app name cannot tell two VS Code windows apart: both are `Code`,
so two projects running side by side produce one indistinguishable stream. That
is the limitation the app labels honestly today, and it stays labelled until a
workspace actually reports itself.

The report carries **workspace identity only**. It never carries source file
contents, keystrokes, terminal output, git diffs or absolute paths. A workspace
name is the user's own label, chosen per window.

## Why the existing bridge, not a new channel

The browser extension already pairs with the app over an authenticated
localhost bridge (`docs/BROWSER_EXTENSION.md`, *Bridge protocol*). Reusing it
means one token, one port, one lifecycle to reason about, and the same
"optional integration, timer works without it" property. A separate socket
would duplicate the pairing flow and add a second thing to secure.

## Payload

`POST /v1/workspace` with the same `Authorization: Bearer TOKEN` header:

```json
{
  "editor_instance_id": "vscode-run-uuid",
  "workspace_id": "installation-local-workspace-id",
  "label": "breadcrumbs",
  "focused": true,
  "window_id": "1"
}
```

| Field | Meaning | Why it is shaped this way |
| --- | --- | --- |
| `editor_instance_id` | Random per editor process, not persisted | Tells a reload from a second window; expires on its own |
| `workspace_id` | HMAC-SHA256 of the canonical folder URI with a random installation key | Lets the app group two windows of one project without ever storing the path |
| `label` | The folder's basename, or the workspace name | The only human-readable field, and the user can see it in the editor |
| `focused` | Whether this window has OS focus | Distinguishes "open" from "in use", which the foreground app can also measure |
| `window_id` | Editor-local window handle | Lets the app drop a report for a window that closed |

Explicitly absent: file paths, file names, branch names, dirty state, cursor
position, open tabs, extension list, machine name. A future field needs its own
sentence in this document and a line in `docs/ACTIVITY.md`.

## Lifecycle

1. **Pair.** Store the bridge token and a separate random identifier key in
   editor secret storage. Share the key across local windows. Workspace IDs
   are pseudonymous. An unkeyed hash would let someone guess predictable
   paths. The label can itself disclose a project name, so preview it first.
2. **Register.** After local opt-in, show the user the ID to copy into
   Breadcrumbs settings. Only explicit confirmation there adds that ID to
   the local allowlist. Reports cannot register IDs. Removing an ID there
   immediately drops its live windows and denies further reports. Disabling
   reporting in the editor also stops renewals. Key rotation requires
   registering new IDs and removing the old ones.
3. **Renew.** On focus gain send a focused report and renew it every 10 seconds
   while focused. On blur or close stop renewals and send a final unfocused
   report clearing only that window. No keystroke triggers a report.
4. **Expire.** After 30 seconds without a renewal, measured by the bridge's
   monotonic clock, drop the window and fall back to the foreground app.
   This tolerates two missed renewals while limiting stale editor attribution.
   Browser reports retain their independent 45-second freshness window.
5. **Pause.** Clear all live workspace context immediately. While paused,
   discard incoming metadata without logging, retaining or queuing it.
   On resume wait for a fresh report. Keep only the user's allowlist settings.

## Authentication and failure

Reject missing or invalid credentials with `401`. While paused, acknowledge
authenticated reports with `204` and discard them. Otherwise reject unknown
or revoked IDs with `403`. Check permission and capture state atomically with
each update. Never replay buffered events. On transport failure wait for the
next heartbeat or focus event. Stop on rejection until paired or approved again.

## What the app shows

When a fresh report exists, the scope line reads the workspace label and
records that the identity came from the editor rather than from the foreground
window. When it does not, the app keeps today's behaviour and today's wording:
the foreground app name, with the existing note that two windows of one editor
cannot be told apart. The report never upgrades a guess into evidence: if the
editor is not the foreground application, its report does not describe what the
user is looking at.

## Test plan

Fixture-based, following `docs/TESTING.md`:

- a positive report sets the workspace scope and marks its origin as the editor;
- a report older than the expiry falls back to the foreground app name;
- an unauthenticated report is rejected and changes nothing;
- a report for a workspace that never opted in is rejected and changes nothing;
- keep focus for five minutes with ten-second renewals and verify continuous
  attribution, then stop renewals and verify fallback at 30 seconds;
- pause with a live window, send another label during pause and verify neither
  label remains after resume until a new report arrives;
- register an ID, accept a report, revoke it and verify immediate removal
  and a 403 on the next report;
- check that the same URI under two installation keys produces distinct IDs;
- two windows of one project group under one `workspace_id`, while two
  projects stay separate;
- with the integration absent, the timer, breaks and app-level scope behave
  exactly as they do today.

## Open questions for the maintainer

1. **Label source.** Folder basename, or the `.code-workspace` file name when
   one is used? The basename is shorter and matches what the window title
   shows; the workspace file name is more accurate when it covers several
   folders.
2. **Multi-root workspaces.** One `workspace_id` for the workspace, or one per
   folder? The proposal assumes one, which keeps grouping simple and makes the
   label unambiguous.
