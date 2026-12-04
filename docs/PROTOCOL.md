# Pingarchy backend protocol (v1)

`Service.qml` starts one backend per shell: `python3 -I -u backend/daemon.py`. They talk newline-delimited JSON (NDJSON) over the process's stdin/stdout, one JSON object per line, UTF-8, each line at most 4 MiB. stderr is for diagnostics only (never secrets). No sockets, no ports.

The backend decides **what** happened and **whether** it deserves a desktop notification (toggles, quiet hours, snooze, dedupe, coalescing). The shell decides **how** it reads (translated text), so notifications follow the user's Omarchy language like the rest of the panel, and hands the text back with `notify`. The backend sends it to `org.freedesktop.Notifications` over the session bus, so repository names and titles never appear on a process command line.

## Requests (shell → backend)

```json
{"id": "q12", "cmd": "refresh", "params": {"force": true}}
```

Every request gets exactly one reply:

```json
{"type": "reply", "id": "q12", "ok": true, "data": {}}
{"type": "reply", "id": "q12", "ok": false, "error": {"code": "rate_limited", "message": "GitHub API rate limit reached; resets at 14:05"}}
```

Unknown commands reply `ok:false, code:"unknown_command"`. Malformed params reply `code:"bad_params"`. A malformed line (not JSON, or no string `cmd`) is logged to stderr and ignored.

| cmd | params | effect |
|---|---|---|
| `hello` | `{"protocol": 1}` | reply `{"protocol": 1, "version": "x.y.z"}`; refuses (`code:"protocol_mismatch"`) on any other protocol number. A `snapshot` event follows. |
| `set_config` | `{"config": Config}` | replace the whole config (see below). Unknown keys are ignored; missing keys take defaults; invalid values are clamped or defaulted, never fatal. The first `set_config` after start starts polling. |
| `refresh` | `{"force": bool}` | sync now. `force:false` (panel opened) re-polls only notifications and PRs, each only if its last run is ≥ 30 s old (notifications: also ≥ `X-Poll-Interval`). `force:true` (refresh button) re-polls every source. Neither ever skips `Retry-After`/rate-limit blocks or an active error backoff. |
| `set_panel_open` | `{"open": bool}` | while open: faster cadence for sources D/E and CI. |
| `set_locked` | `{"locked": bool}` | while locked: no polling. Unlock triggers an immediate sync. |
| `mark_read` | `{"key": str, "seen": int, "account": str}` | item key of an inbox item. If it maps to a notification thread, `PATCH /notifications/threads/{id}`, and hide it locally until it changes again; a non-thread item is only hidden locally. `seen` is the item's `updatedAt` as the user saw it: a thread that has changed since replies `code:"changed"` and nothing changes. That is checked twice: against the last fetch when the command arrives, and against GitHub's current copy (`GET /notifications/threads/{id}`) right before the write. A thread the inbox does not show (filtered out: muted repo, bot, org filter...) replies `code:"not_found"`. |
| `mark_all_read` | `{"items": [{"key": "notif:<id>", "seen": int}], "account": str}` | mark exactly these threads read (1–200: the unread threads the confirmation counted), one `PATCH /notifications/threads/{id}` each, each right after `GET /notifications/threads/{id}` confirms GitHub's copy has not changed since `seen`. A thread the inbox does not show, or that has changed since `seen` (in the last fetch or on GitHub), is skipped, stays unread and is shown again; a key listed twice counts once. Reply `{"marked": int, "skipped": int, "skippedKeys": [str], "expired": int}`, once every call is done. Threads not reached within the 10-minute window (see "Write deadlines") are left unread and shown again too, counted in `expired` and listed in `skippedKeys`. There is no account-wide `PUT /notifications`, so nothing filtered out, hidden, or newer than the confirmation is marked. |
| `mute_thread` | `{"key": str, "seen": int, "account": str}` | `PUT /notifications/threads/{id}/subscription {"ignored": true}`, then `PATCH /notifications/threads/{id}` (mark read); the panel's confirmation says both. `seen` as for `mark_read`, and checked on GitHub again right before each of the two writes: if the thread changed before the mute, nothing is sent (`code:"changed"`); if it changed while the mute was sent, it stays muted but is left unread and shown again. Replies `{"markedRead": bool}`. |
| `snooze` | `{"key": str, "minutes": int, "account": str}` | hide item until then (1–10080). It comes back when snooze ends or the item changes. |
| `snooze_all` | `{"minutes": int}` | no desktop notifications until then (0 = cancel). Badge still updates. |
| `dismiss` | `{"key": str, "account": str}` | hide a non-thread item (CI run, activity entry) locally. |
| `rerun_failed` | `{"repo": "o/r", "runId": int, "seen": int, "account": str}` | `POST /repos/{o}/{r}/actions/runs/{id}/rerun-failed-jobs`. `seen` is the CI item's `updatedAt` as the user saw it (when the confirmation opened); if the run has changed since (re-run, cancelled...), in the last fetch or in GitHub's current copy (`GET /repos/{o}/{r}/actions/runs/{id}`, right before), it replies `code:"changed"` and nothing is sent. A run the CI tab does not show (muted repo...) replies `code:"not_found"`. |
| `approve_run` | `{"repo": "o/r", "runId": int, "seen": int, "account": str}` | `POST /repos/{o}/{r}/actions/runs/{id}/approve` (fork PR waiting for approval). `seen` as for `rerun_failed`. |
| `diagnostics` | `{}` | reply with non-secret state: version, auth source, scopes, rate limit, per-source last status/time, DB path, log path. |
| `notify` | `{"headline": str, "body": str, "urgency": "low"\|"normal"\|"critical", "glyph": str, "replacesId": int, "actions": [{"label": str, "argv": [str]}], "account": str, "details": bool, "key": str}` | show a desktop notification over the session bus with Omarchy's `omarchy-glyph`, `omarchy-actions` and `omarchy-exec-argv` hints; reply `{"id": int}`. At most 3 actions; each `argv` must start with `omarchy-shell` and every word must match `[A-Za-z0-9._-]{1,64}`, so no repository, title or item key can be put on a command line (the shell passes random tokens instead). `code:"notify_unavailable"` when the bus or `python-gobject` is missing. `account` is required: the `account` of the `notify` event it words (a login, or `""` for a notice about no account, such as signed out). One that names an account is shown only if that is still the verified account, checked under the lock an account switch resets under; otherwise it replies `code:"account_changed"` and nothing is shown. `details` is required too: true only if the card shows the repository, title or person (the event's `details`, and the setting still on when the shell worded it). Under the same lock, which `set_config` and `snooze_all` also change their settings under, the settings are applied again as they are at display time: `details: true` once `notificationDetails` is off replies `code:"details_off"` (the shell words it again without details), and desktop notifications off, a snooze, or quiet hours (unless `urgency: "critical"` and urgent alerts are let through) reply `code:"suppressed"`. Nothing is shown in either case. `key` (optional, `""` for a summary) is the item a single card is about. It goes over this pipe only, never on a command line. A card whose item has since been muted, filtered out, set to a level without pop-ups, snoozed or dismissed is refused the same way (`suppressed`). The shell sends a change to desktop notifications or details at once, without the usual debounce. Because commands are handled one at a time in order, every card sent after it is checked against it. When `set_config` turns details off, the cards already showing are taken off the open list under the lock and withdrawn before it replies. That includes one the shell sent just before the change, which was handled first. The shell shows the setting as still applying until that reply arrives. A card that names an account is sent with the standard `transient` hint, so the notification service keeps it out of its history and does not restore it after a restart (the panel keeps everything; the card is only the alert; under Omarchy's Do Not Disturb such a card is dropped rather than filed). It also always times out on its own: 8 s, or 30 s for `urgency: "critical"`, which is sent as normal urgency with that expiry rather than as critical (a critical card waits until dismissed). While Omarchy is quiet (Do Not Disturb, a fullscreen window) it keeps a card already on screen exactly as it is, ignoring its sender's updates and close, so its own expiry is what removes it after an account switch. The backend keeps the ids `Notify` returned for those cards while they are open (it listens for `NotificationClosed`). When a verified switch to another account clears the previous account's data, or the user turns `notificationDetails` off, it withdraws each one still open: first a `Notify` with that `replaces_id` that overwrites it in place with a neutral, transient card (summary `Pingarchy`, no body, no actions), because a card already on screen outlives its sender's close in Omarchy, then `CloseNotification`. A card Omarchy is keeping frozen while quiet leaves within its expiry (at most 30 s), unless its notification list is open, which pauses every card's timeout until it closes; neither can be undone by the sender, which is why a card names nothing of its account unless `notificationDetails` is on (see the `notify` event). `replacesId` is honoured only for one of the current account's open cards; anything else (another app's card, a closed or withdrawn one, a notice about no account) shows a new card. |
| `mark_activity_seen` | `{"account": str}` | set `activitySeenAt` = now (persisted), so `counts.activityNew` becomes 0; reply `{"activitySeenAt": ms}` and a fresh `snapshot` follows. The panel sends it when the Activity tab is shown. |

`repo` must match `^[A-Za-z0-9_.-]{1,39}/[A-Za-z0-9_.-]{1,100}$`; `runId` and thread ids must be positive integers below 2^53; `key` at most 200 chars. Anything else → `bad_params`.

## Events (backend → shell)

### `snapshot`

The whole state, sent after `hello`, after each sync that changed anything, and after any command that changed state. Debounced to at most one per 250 ms.

```json
{"type": "snapshot", "data": Snapshot}
```

```jsonc
Snapshot = {
  "protocol": 1,
  "version": "1.0.0",
  "auth": {
    "state": "checking" | "ok" | "signed_out" | "no_token",
    "source": "gh" | "env" | "",
    "login": "octocat",
    "avatarUrl": "https://avatars.githubusercontent.com/u/…",   // only https://avatars.githubusercontent.com/
    "scopes": ["repo", "read:org", "workflow", "gist"],
    "missing": [{"feature": "sponsors", "scope": "read:user"}]   // per-feature degradation, may be empty
  },
  "sync": {
    "state": "idle" | "syncing" | "offline" | "rate_limited" | "error",
    "lastSyncAt": 1764532800000,     // ms epoch of last fully successful notifications sync, 0 = never
    "nextSyncAt": 1764532860000,
    "error": "",                     // short English diagnostic for the last failure, plain text
    "retryAt": 0                     // ms epoch; set while offline/rate_limited/error backoff
  },
  "rate": {"remaining": 4812, "limit": 5000, "resetAt": 1764534000000},
  "quiet": {
    "snoozedUntil": 0,               // ms epoch, 0 = not snoozed
    "quietHours": false,             // currently inside configured quiet hours
    "locked": false
  },
  "counts": {
    "needsYou": 3,                   // inbox items with group in NEEDS_YOU groups, not hidden
    "ci": 1,                         // CI items with severity "error" or kind in {workflow_approval, deployment_approval}
    "ciDefaultFailing": true,        // any ci_failed_default currently unresolved
    "activityNew": 5                 // activity items newer than activitySeenAt
  },
  "inbox":    [Item, …],            // ≤ 200, newest first
  "ci":       [Item, …],            // ≤ 100, failing/waiting first, then newest
  "activity": [Item, …],            // ≤ 100, newest first
  "repos":    [Repo, …],            // owned repos, ≤ 500, sorted by pushedAt desc
  "stats": {
    "stars": 248, "starsWeek": 12,
    "forks": 31, "forksWeek": 2,
    "followers": 14, "followersWeek": 1,
    "sponsors": 2, "sponsorsWeek": 0,
    "sponsorsAvailable": true
  },
  "sparks": {"o/r": [n0, …, n29]},  // star totals per day, oldest first, 30 entries, only repos with ≥1 star; ≤ 20 repos
  "activitySeenAt": 1764532800000
}

Item = {
  "key": "notif:123456789",         // stable id used by every command
  "kind": Kind,
  "group": "review" | "assigned" | "mention" | "your_repos" | "your_prs" | "ci" | "security" | "activity" | "system",
  "repo": "octocat/hello-world",
  "number": 142,                    // issue/PR number, 0 if none
  "title": "Add worktree cleanup on exit",  // plain text, ≤ 300 chars, control chars stripped
  "actor": "mira-dev",              // login, ≤ 39 chars, may be ""
  "detail": "",                     // optional extra line, plain text ≤ 200 (e.g. "$5 / month", "build (ubuntu-latest)")
  "url": "https://github.com/octocat/hello-world/pull/142",  // always https://github.com/…
  "updatedAt": 1764532000000,
  "severity": "info" | "warn" | "error" | "good",
  "unread": true,
  "threadId": 123456789,            // notification thread, 0 if none
  "runId": 0,                       // Actions run, 0 if none
  "canRerun": false,                // CI failed run the user can re-run
  "canApprove": false               // fork run waiting for approval
}

Repo = {
  "name": "octocat/hello-world", "private": false, "archived": false, "fork": false,
  "stars": 64, "forks": 3, "openIssues": 5, "openPrs": 2,
  "pushedAt": 1764530000000, "url": "https://github.com/octocat/hello-world",
  "ci": "passing" | "failing" | "running" | "none"
}
```

`Kind` (each is also a notification category key in `Config.levels`):

| kind | group | default level | source |
|---|---|---|---|
| `review_requested` | review | notify | notifications `review_requested`, GraphQL `review-requested:@me` |
| `mention` | mention | notify | notifications `mention`, `team_mention` |
| `assign` | assigned | notify | notifications `assign`, GraphQL `assignee:@me` |
| `issue_opened` | your_repos | notify | notification on an owned repo whose `latest_comment_url == subject.url` (thread is the issue itself) |
| `pr_opened` | your_repos | notify | same, PullRequest |
| `comment` | your_repos | badge | other Issue/PR/Discussion threads (`comment`, `author`, `subscribed`, `state_change`, `manual`) |
| `changes_requested` | your_prs | notify | GraphQL `author:@me is:open is:pr`, `reviewDecision == CHANGES_REQUESTED` |
| `merge_conflict` | your_prs | notify | same, `mergeable == CONFLICTING` |
| `pr_approved` | your_prs | notify | same, `reviewDecision == APPROVED` and checks not failing |
| `ci_failed_default` | ci | notify | Actions run on the repo's default branch, conclusion `failure`/`timed_out`/`startup_failure`; also `ci_activity` threads whose title says failed on the default branch |
| `ci_failed_pr` | ci | notify | failed run on any other branch, tag or release ref of an owned repo, only while the branch heads an open PR (one of yours, or listed in the run's `pull_requests`) or you triggered it < 48 h ago; or your PR's `statusCheckRollup == FAILURE` |
| `ci_recovered` | ci | notify | newest run of a workflow+branch succeeded after a notified failure (for `ci_activity` threads: workflow+branch parsed from the title) |
| `workflow_approval` | ci | notify | run `status == action_required` (fork PR) |
| `deployment_approval` | ci | notify | notifications `approval_requested`, or run `status == waiting` with pending deployments the user can approve |
| `security_alert` | security | notify | notifications `security_alert` / subject `RepositoryVulnerabilityAlert`, `RepositoryDependabotAlertsThread`, `SecretScanningAlert`, `CodeScanningAlert` |
| `release` | activity | off | subject `Release` |
| `discussion` | activity | badge | subject `Discussion` not matched above |
| `star` | activity | badge | star count delta + `stargazers(orderBy STARRED_AT)` |
| `fork` | activity | badge | fork count delta + `forks(orderBy CREATED_AT)` |
| `follower` | activity | badge | `GET /user/followers` diff |
| `sponsor_new` | activity | notify | `sponsorsActivities` `NEW_SPONSORSHIP` |
| `sponsor_cancel` | activity | badge | `CANCELLED_SPONSORSHIP` |
| `sponsor_tier` | activity | notify | `TIER_CHANGE` |
| `milestone` | activity | notify | repo star total crosses 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000 |
| `system` | system | notify | signed out, missing scope, repeated failures (each once until resolved) |

Inbox = groups review, assigned, mention, your_repos, your_prs, security. CI tab = group ci. Activity tab = group activity. `counts.needsYou` counts unread, unhidden inbox items whose level is not `off`.

### `notify`

```json
{"type": "notify", "data": {
  "mode": "single" | "summary" | "away",
  "items": [Item, …],                 // single: exactly 1; summary/away: up to 5 examples
  "counts": {"review_requested": 2, "issue_opened": 1},   // summary/away: all events rolled in
  "total": 3,
  "urgent": false,                    // true when any item is ci_failed_default or security_alert
  "account": "login",                 // the verified account it is about; "" when none (signed out, new token not verified yet)
  "details": false                    // the config's notificationDetails
}}
```

Unless `notificationDetails` is on, every item except a `system` one (signed out, missing scope, sync failing: nothing private) keeps only `key`, `kind`, `group`, `url`, `updatedAt` and `severity`, with no repository, number, title, person or detail, and the shell words the card from the kind alone ("Review requested" / "Open Pingarchy to see it"). The shell keeps `key` and `url` behind the buttons' random token and never shows them. A card can stay on screen after an account switch: Omarchy keeps a visible card while its notification list is open (its timeout pauses) and freezes it while quiet (Do Not Disturb, a fullscreen window), and no sender can remove it then. So by default no card shows anything of the account it was about. Summaries show only counts per kind either way. The settings also apply to events the shell still has queued: turning desktop notifications off drops them, and turning details off strips the same fields from each one before it is worded. The backend checks again when the card is shown (see the `notify` command).

Rules the backend applies before emitting:

1. Level must be `notify` for the item's kind, `desktopNotifications` true, not snoozed, not muted (repo, CI-of-repo, org filter, bot filter, draft filter).
2. Every event key is emitted at most once ever (`seen_events` table), across restarts.
3. **Baseline:** the first successful sync of a source, and a repo seen for the first time, record everything as seen and emit nothing.
4. Inside quiet hours: hold events; when quiet hours end emit one `away` notify with everything held (unless `urgent` and `quietHoursAllowUrgent`).
5. After a gap of more than 24 h since the last successful sync, everything new rolls into one `summary`.
6. More than 3 eligible events in one sync → one `summary`.
7. CI flap: a failure whose run is re-run and succeeds within 120 s is not emitted. `ci_recovered` only follows a failure that was emitted.
8. Star events with `starMode` `digest` are held and emitted as one `summary` of kind `star` at most every `starDigestHours` hours; `milestones` emits only `milestone`; `each` emits each star; `off` emits nothing (badge still counts).

The shell sends the notification back with the `notify` request, and a new summary replaces the previous one (`replacesId`), so summaries never stack. The card's buttons carry a random token that maps, in the shell's memory, to the item and to `account`. Their actions send that login as `account`, so they only ever act for the account the notification was about (see "Backend notes"). An account switch drops the old tokens and any notification still queued for the old account.

A single card's token also keeps the item's `updatedAt` as the card shows it, sent as `seen`, so Open or Mark read on an old card never marks newer activity read. A summary lists only a few examples of what it rolls up, so it has no button that marks anything, just **Open panel**: Mark all read is in the panel, which counts exactly the threads it will mark and asks first.

The shell's IPC methods behind those buttons (`omarchy-shell pl0xuee.pingarchy openItem|markRead <token>`) change something only for a token the shell issued for the signed-in account. Anything else can at most open a page: a token from before a restart or for another account, or a raw item key (cards sent by 0.1.0–0.1.2). The Mark all read buttons on summary cards sent by earlier versions (`markAllRead`, 0.1.0–0.1.3, and `markSummaryRead <token>`, 0.1.4–0.1.6) only open the panel.

### `log`

`{"type": "log", "data": {"level": "warn", "message": "…"}}`: optional, plain text, for the panel's diagnostics view.

## Config (shell → backend via `set_config`)

```jsonc
Config = {
  "desktopNotifications": true,
  "notificationDetails": false,       // put repository, title and person on desktop cards (see "notify")
  "levels": {"review_requested": "notify", "comment": "badge", …},   // per Kind: "notify" | "badge" | "off"; missing → default table above
  "quietHoursEnabled": false,
  "quietHoursStart": "22:00",             // HH:MM local time; may wrap midnight
  "quietHoursEnd": "08:00",
  "quietHoursAllowUrgent": false,
  "pollIntervalSec": 60,                  // 60–3600; GitHub's X-Poll-Interval is a floor
  "ciRepoActivityDays": 30,               // 1–365: only repos pushed within this window are polled for CI
  "ignoreBots": true,
  "botLogins": ["dependabot[bot]", "renovate[bot]", "github-actions[bot]"],  // extra entries appended by user, ≤ 50
  "ignoreDrafts": false,
  "starMode": "digest",                   // each | digest | milestones | off
  "starDigestHours": 24,                  // 1–168
  "mutedRepos": ["owner/name"],           // ≤ 500; no inbox, CI or activity items, no notifications
  "mutedCiRepos": ["owner/name"],         // ≤ 500; CI items hidden, no CI notifications
  "excludeOrgs": ["some-org"],            // ≤ 100, owner logins
  "onlyOrgs": [],                         // when non-empty, only these owners
  "githubStatusCheck": false
}
```

## Storage

`$XDG_STATE_HOME/pingarchy/` (default `~/.local/state/pingarchy/`), mode `0700`:

- `state.db`: SQLite, WAL, mode `0600`. Tables: `meta(key, value)` incl. `schema_version`; `http_cache(url, etag, last_modified, body, fetched_at)`; `seen_events(key, first_seen)`; `hidden(key, until, updated_at)`; `snapshots(repo, day, stars, forks)`; `followers(login)`; `baseline(source)`; `held(key, payload, created_at)`; `kv_state(key, value)`.
- `daemon.log`: rotated at 1 MiB × 3, token-scrubbed.

Never stored: tokens or any `Authorization` header.

## Security invariants

- Only `https://api.github.com` receives the token. Redirects to any other host are refused, and a write (`POST`, `PATCH`, `PUT`) follows no redirect at all: it is sent once, to the URL it was made for, and a 3xx fails it. 30 s connect/read timeouts, 5 MiB body cap.
- Every string that leaves the backend (items, error replies, scopes) is bounded and stripped of Unicode categories Cc, Cf and Cs (controls, zero-width/bidi/format characters incl. U+00AD, U+061C, U+180E, U+200D, tags U+E0000–E007F); newlines become spaces. URLs are rebuilt from validated repo/number/run ids, never passed through from the API.
- Output lines are written as UTF-8 bytes regardless of the process locale.
- No subprocess other than `gh auth token` (argv list, 10 s timeout). The token is read from its stdout and kept only in memory.

## Backend notes

Decisions the backend made where the spec above left room. None of them change a message shape.

**Commands**
- `mark_activity_seen` was added (see table). It also tolerates an optional `at` (ms, clamped to now). `activitySeenAt` starts at the backend's first-run time, so history from before install is never "new".
- Remote commands (`mark_read`, `mark_all_read`, `mute_thread`) hide the item locally at once (a snapshot follows right away) and reply once the GitHub call finishes. A failed call replies `ok:false` and puts the threads it did not mark back as they were (still unread on GitHub; a snoozed thread stays snoozed). Every GitHub write (`mark_read`, `mark_all_read`, both writes of `mute_thread`, `rerun_failed`, `approve_run`) first reads GitHub's current copy of that thread or run and sends nothing if it changed after `seen`. GitHub has no conditional write for these, so the read and the write are two requests sent back to back; activity landing between them (milliseconds) can't be detected.
- Write deadlines. The GitHub write commands (`mark_read` on a thread, `mark_all_read`, `mute_thread`, `rerun_failed`, `approve_run`) run one at a time on a queue. Each one gets a window from the moment the backend receives it: 20 s, or 10 minutes for `mark_all_read`. Nothing of that command, read or write, is sent after its window, nor once the backend is stopping. The check runs on every send, including the one re-send the client makes after a 401 (once it has re-read the same token), at two points. The first is after everything that can wait, such as reading the token. Reading the token never waits on a token reload: `gh auth token` runs outside the lock. The second is inside the connection once it is established (DNS, TCP, TLS), right before the first byte of the request is written. Both points also recheck the account and the rate limit (see below). A command still waiting in the queue when its window ends (behind a long `mark_all_read`, say) is answered right then with `code:"expired"`, and nothing of it is sent. A command whose window ends partway through stops there: a single action replies `code:"expired"` with nothing sent, `mute_thread` after the mute replies `{"markedRead": false}`, and `mark_all_read` leaves the rest unread (`expired`). Every hidden item that was not marked is shown again. So at most one send is still in flight when the window ends: it takes at most 60 s, and re-reading the token after a 401 at most 10 s, before the next check stops the command. Every command gets its final answer within its window plus 70 s. The shell waits longer than that, 3 minutes (15 for `mark_all_read`), so it always gets the real outcome, and nothing reaches GitHub after it stopped waiting. If it still times out (the backend is stuck), it says there is no answer yet and applies the answer when it arrives instead of dropping it. When the backend stops, no new request starts.
- `mute_thread` on a key that is not a notification thread replies `bad_params`.
- `refresh` replies `{"queued": true}`. While the client is blocked by `Retry-After`/rate-limit reset it replies `ok:false, code:"rate_limited"`.
- In a locked-out second instance (see below), remote commands reply `code:"busy"`. Local commands still answer.
- Every command that changes the account's state, on GitHub or only locally (`mark_read`, `mark_all_read`, `mute_thread`, `rerun_failed`, `approve_run`, `snooze`, `dismiss`, `mark_activity_seen`), names the account it was made for in `account` (a GitHub login, compared case-insensitively): the panel sends the login signed in when the action was started (when its confirmation opened), a notification's buttons send the login the notification was about. Before anything changes, locally or on GitHub, that must be the verified account, meaning the current token was confirmed with `GET /user` to belong to it. Otherwise the reply is `code:"account_changed"`. The check and the local change run under the same lock an account switch holds.
- A queued call is bound to the verified token's fingerprint and is sent only with that same token. If `gh` switches accounts before it runs, it replies `code:"account_changed"` and nothing reaches GitHub. For the write commands this is checked again at both points of the last check (see "Write deadlines"): the token is still the one the request carries, that token is still the verified account the command was made for, and no rate-limit block has started. So a token change or account verification that happens while the connection is being set up stops the request before its first byte. A write hides its items locally first and puts them back as they were (a snooze stays a snooze) if it fails, expires or is refused. That rollback only goes back into the account the write was made for: once a verified switch to another account has emptied the local state, an old write's rollback is dropped, so none of the previous account's thread keys or snooze times reach the new account's state. A new token for the same account keeps the state, and the rollback still applies. Each sync is bound the same way: if the token changes mid-sync, nothing more is fetched, and the next tick verifies the new account (and clears the old account's data if it differs) first.
- `mark_read` / `mute_thread` on a thread, and `rerun_failed` / `approve_run` on a run, that is not one of the current account's items reply `code:"not_found"`. `mark_read` on a non-thread item, `snooze` and `dismiss` only hide it locally, and `mark_activity_seen` only moves the activity badge, but that is the account's state (an account switch clears it), so their account is checked the same way. `snooze_all` (and the `snoozeAll` IPC method) takes no account on purpose: it only pauses desktop notifications, the setting is kept across accounts, and it never changes anything on GitHub.
- Error codes besides the ones above: `github_error`, `offline`, `signed_out`, `no_token`, `account_changed`, `forbidden`, `not_found`, `server_error`, `bad_response` (from remote commands).

**Snapshot and sync state**
- Items whose level is `off` are left out of the lists entirely (and do not count).
- While auth is `signed_out`/`no_token`, `sync.state` stays `idle`; `auth.state` tells the story.
- The single-instance lockout snapshot has `sync.state:"error"`, `sync.error:"Another Pingarchy backend is running"`, and no polling.
- A notification thread and a GraphQL hit for the same review request or assignment show once in the inbox; the notification item wins.

**Notify policy**
- `system` items are only ever sent via `notify`, never in a list. Their `title` is English text and `detail` holds the condition id: `signed_out`, `missing_scope:<feature>` or `sync_failing` (5 consecutive notification-source failures). Each fires once until the condition clears.
- Star notifications follow `starMode`. The `star` level only gates visibility (`off` = hidden and silent). `milestone` needs level `notify` and `starMode != "off"`. The threshold is in `number` and in `detail`.
- The 24 h gap rule rolls into a summary only when there are at least 2 events. A single event stays `single`.
- Snoozed (`snooze_all`) events are dropped. Quiet-hours events are held and released as one `away` summary once both quiet hours and snooze are over. Held items that are no longer visible (read, hidden, filtered) are dropped from that release. Held items (the `away` release and the star digest) are the stored account's: they are released only while the current token is verified to be that account. After a `gh` switch they wait (not lost if it turns out to be the same account) and are cleared with the rest of the previous account's data if it is another one.
- Review/assign events found by both the notifications and the GraphQL source are deduplicated with a 24 h alias on `{kind}:{repo}#{number}`.
- Events for filtered items (muted repo, org filter, bot, draft) are recorded as seen silently, so unmuting later never replays them.
- The CI flap window uses the run's `updated_at` + 120 s. A failure that a re-run replaces within that window is never notified, and neither is its recovery.

**Sources**
- `ci_activity` threads on repos that the Actions source polls are ignored (the Actions source is authoritative). On other repos only failure titles on the default branch (or any branch, as `ci_failed_pr`, dropped once older than 48 h unless the branch heads one of your open PRs) become items. When a repo's default branch is unknown, `main` and `master` count as default. A failure thread with a newer success thread for the same workflow+branch is resolved (no item; inside the flap window not notified either).
- CI polling is tiered: repos pushed in the last 24 h, with running workflows or a pending flap check poll at the normal CI cadence (180 s, 60 s with the panel open); other repos inside `ciRepoActivityDays` at most every 15 min. At most 60 repos per cycle, ETag/304 throughout.
- Failed runs on non-default refs that are neither PR heads nor your own recent (< 48 h) runs are left out of the CI list and do not make a repo `failing`. An item kept only by the 48 h rule disappears when it ages out, even before the next poll.
- The PR `statusCheckRollup` path for `ci_failed_pr` is skipped for repos the Actions source polls.
- The "new repo is a baseline" rule applies to CI runs and repo stats, not to notifications.
- Invitation threads (`RepositoryInvitation`) map to `comment` with the `/invitations` URL.
- For new `issue_opened`/`pr_opened` threads the backend fetches the issue/PR (at most 10 per sync) to fill `actor` and draft state, so the bot and draft filters work. Other notification items have `actor: ""`.
- `canRerun` is true when token scopes are unknown (fine-grained tokens send no `X-OAuth-Scopes`); GitHub decides on the actual call.
- Star/fork actors come from the latest 10 stargazers/forks of each repo whose count rose (one batched GraphQL query per 20 repos), so a jump of more than 10 between syncs names only 10. The follower diff compares the complete login set (every page of `/user/followers`, ETag per page) up to 5000 followers; above that no follower events are derived. The first complete set after an upgrade is a silent baseline.
- A repo that returns an API error for its runs is skipped for that cycle; the other repos still poll.
- A failed author lookup for a new issue/PR (5xx, bad JSON) keeps the item without `actor` and is retried next sync; it never fails the notifications source.
- The notifications list commits page 1's ETag only after every page arrived, so a failed later page cannot turn into a 304 that hides new threads.
- A token GitHub answered 401 for is not used again for 10 minutes, then retried (a 401 can be transient); a different token is picked up at once.
- Scheduling runs on wall time (it lines up with GitHub's reset/`Retry-After`/`updated_at`); a backward wall-clock step, detected against the monotonic clock, shifts all pending due times so polling never stalls. The worker thread survives any exception; uncaught thread exceptions go to the scrubbed log.
- `githubStatusCheck` is accepted and stored but does nothing in v1 (it would need a host other than api.github.com).

**Storage**
- Extra columns beyond the list above: `hidden.hidden_at`, `held.bucket` (`away` or `digest`), `followers.first_seen`, `baseline.at`.
- A corrupt DB is moved to `state.db.corrupt-<ts>`, and a DB with a newer schema to `state.db.newer-<ts>`. Both start fresh with a silent rebaseline.
- State lives in `$XDG_STATE_HOME/pingarchy` (default `~/.local/state/pingarchy`). The daemon refuses to start if that directory, or a file in it, is a symlink, is not owned by the user, or cannot be made private (0700 directory, 0600 files). There are no environment overrides; tests build the daemon with a fake transport from `tests/fake_daemon.py`.
