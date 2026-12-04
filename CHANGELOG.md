# Changelog

## 0.1.20 (2026-12-04)

- Turning notification details off takes effect before the settings show it as done. The change goes to the backend at once instead of after the usual short delay. The backend handles one command at a time, in order, so every card after it is checked against the new setting. A card that was already on its way is shown first, then taken down along with every other card showing details, before the backend confirms the change. Until then the setting reads "Applying…". Turning desktop notifications off is sent at once too.
- A notification still waiting to be shown is dropped if its item was muted, filtered out by your organization filters, turned down from Notify, snoozed or dismissed in the meantime. The backend checks this when the card is shown.

## 0.1.19 (2026-12-04)

- Turning notification details off now also covers notifications that haven't been shown yet. The shell strips the repository, title and person from every notification still waiting, and words it without them. The backend also checks the setting when a card is shown, under the same lock the setting changes under. A card worded with details after they were turned off is refused, and the shell words it again without them.
- The other notification settings apply at display time too. A notification waiting to be shown when you turn desktop notifications off, snooze, or quiet hours begin is dropped instead of shown. Urgent alerts still get through quiet hours if you let them. Turning desktop notifications off also clears the shell's queue right away.

## 0.1.18 (2026-12-04)

- Notification cards no longer show anything private by default. A card says only what happened, like "Review requested" or "Checks failed", with "Open Pingarchy to see it". There's no repository, title, number or person on it, and no detail line. Omarchy keeps a card on screen while its notification list is open, and freezes it during Do Not Disturb or a fullscreen window, and a sender can't remove it then. So a card that outlives an account switch has nothing of the previous account on it. The backend removes those fields before the notification reaches the shell. Summaries still show only counts per kind. Notices about Pingarchy itself (signed out, missing scope) keep their text.
- A new setting, **Show details in notifications** (off by default), puts the repository, title and person back on cards. Its description says such a card can keep showing them in the cases above.
- Turning that setting off also takes down any cards still showing details, the same way an account switch does.

## 0.1.17 (2026-12-04)

- Notification cards always time out on their own: after 8 seconds, or 30 for urgent ones (a failing default branch, a security alert). Urgent cards used to wait until dismissed. During Do Not Disturb or a fullscreen window, Omarchy freezes cards already on screen, so Pingarchy can't blank or close them after an account switch. Their own timeout is what removes them, so a previous account's card is gone within 30 seconds at most.

## 0.1.16 (2026-12-04)

- Pingarchy's notification cards no longer stay in Omarchy's notification history. They are marked transient, so the notification center doesn't keep them or bring them back after a restart, and Do Not Disturb skips them instead of filing them. Everything stays in the panel.
- When you switch to another GitHub account, the previous account's cards still on screen are blanked first, then closed. Closing alone left a visible card showing its text in Omarchy. Cards you already dismissed are left alone, so no blank card pops up for them.
- A new card can only replace Pingarchy's own open card for the same account. It can no longer replace a card from before a switch, a closed one, or another app's.

## 0.1.15 (2026-12-04)

- Desktop notifications belong to the GitHub account they are about. One already on its way when you switch accounts is dropped instead of shown. When the switch to another account is confirmed, the previous account's cards still on screen are closed.
- Held notifications (the "while you were away" summary after quiet hours, and the star digest) only go out while the current token is confirmed to be the account they came from. After a `gh` switch they wait, and they are cleared with the rest of the old account's data if the new token is a different account.

## 0.1.14 (2026-12-04)

- An action that fails after you switch GitHub accounts no longer puts anything back into the new account. Actions hide their items right away and restore them (snoozes included) if they fail or run out of time. That restore now only happens for the account the action was made for. After a switch to another account it is dropped, so the previous account's notifications and snooze times never show up in the new account's state. A new token for the same account still restores normally.

## 0.1.13 (2026-12-04)

- A GitHub action is never sent with a token for another account. Right before the first byte goes out, once the connection is set up, Pingarchy checks again that the token it is about to send is still the current one and still belongs to the account the action was made for. If `gh` switched accounts, or a different account was verified while the connection was being made, the action is cancelled unsent (account changed) instead of going out with the old token.
- The same last check also stops a request if GitHub's rate limit kicked in while it was connecting, instead of sending it anyway.

## 0.1.12 (2026-12-04)

- An action's deadline and the shutdown check now run at the last moment before each send. That is after the token has been read, so a write that waited on a token reload stops there instead of going out late. It runs again inside the connection once DNS, TCP and TLS are done, right before the first byte of the request is written.
- Reloading the GitHub token (`gh auth token`, up to 10 seconds) no longer blocks other requests. They keep using the current token, and the new one is swapped in once it is read.

## 0.1.11 (2026-12-04)

- An action's deadline is checked before every send to GitHub, not only the first. If GitHub answers a write with 401, Pingarchy re-reads the token and may send it once more. That second send now also stops if the deadline has passed or the backend is stopping. The same applies to the other re-send (a 304 answered without a cached copy).
- A write to GitHub (re-run, approve, mark read, mute) never follows a redirect. It is sent once, to the URL it was made for, and a redirect fails it instead of being replayed somewhere else.

## 0.1.10 (2026-12-04)

- GitHub actions have a deadline. Re-run, Approve, Mark read and Mute are sent within 20 seconds of when you trigger them, or not at all: one still waiting after that (for example behind a long Mark all read) is cancelled unsent, and the item is shown again. Mark all read gets 10 minutes, and threads it didn't reach in time stay unread, with a toast saying how many.
- The panel always hears how an action ended. It waits longer than the backend's deadline, so it can no longer report a timeout and then have the action go through anyway. If the backend is ever stuck, the panel says there is no answer yet, and reports the real result when it arrives instead of dropping it.
- Nothing more is sent to GitHub once the backend is stopping.

## 0.1.9 (2026-12-04)

- **Mute** says what it does: its confirmation now reads "Mute … on GitHub and mark it read?". GitHub's copy of the thread is checked again right before it is marked read, not only before the mute. If new activity arrived while the mute was being sent, the thread stays muted but unread, shows up again, and a toast says so.
- A desktop notification's **Open** button reads **Open and mark read** for GitHub notifications, and the panel hint for an unread thread reads `⏎ open + read`, since opening one marks it read.

## 0.1.8 (2026-12-04)

- Every GitHub action checks GitHub's current copy right before it is sent, not only Pingarchy's last fetch. Mark read, Mark all read and Mute read each thread first and leave it unread if it has new activity after the version you saw. Mark all read shows those threads again and says how many.
- **Re-run** and **Approve** act on the run as you saw it when you confirmed. If it was re-run, cancelled or otherwise changed since, in Pingarchy's last fetch or on GitHub, nothing is sent.
- Re-run and Approve only work on runs the CI tab shows. A run from a muted repo is refused, whatever the shell asks.

## 0.1.7 (2026-12-04)

- **Mark all read** in the panel marks exactly the notifications its confirmation counted, one thread at a time. It no longer sends GitHub's account-wide "mark everything before this time read", which also marked notifications Pingarchy filters out or hides, and ones that arrived while the dialog was open. It also no longer hides CI items. A notification Pingarchy has seen change after you confirmed stays unread, and a toast says how many. Pressing `A` only works on the Inbox tab.
- **Mark read** and **Mute** act on a thread as you saw it. If Pingarchy has fetched new activity on it since, nothing is changed. A desktop notification's buttons remember the version the card shows, so an old card can't mark newer activity it knows about read. (GitHub has no conditional "mark read", so activity not fetched yet, normally under a minute old, can't be detected.)
- The backend only marks or mutes threads the inbox actually shows. A thread filtered out (muted repo, bots, org filter) is refused, whatever the shell asks.
- Summary notifications only offer **Open panel**. A summary shows a few examples of more events, so a button on it could not say what it would mark. Mark all read buttons on summaries from earlier versions now open the panel.
- If marking fails, the notifications that were not marked come back as they were (a snoozed one stays snoozed) instead of staying hidden.

## 0.1.6 (2026-12-04)

- The tokenless **Mark all read** button on summary notifications sent by Pingarchy 0.1.0–0.1.3 no longer marks anything. It names no account, so after an update or an account switch a card still on screen could have marked another account's notifications read. It now just opens the panel, where Mark all read asks first.
- Notification buttons change something only when they carry a token issued for the signed-in account. A raw item key (cards from 0.1.0–0.1.2), a token from before a restart, or one for another account can only open a page; it never marks read, mutes or hides anything.
- Local changes to an account's state are bound to the verified account too, like every GitHub action: Dismiss, Snooze, Mark read on a CI run, and marking the Activity tab seen. A stale card or request can't hide the next account's items or clear its activity badge. This replaces 0.1.5's "works while signed out", which had no account to bind to; signed out, these now say "Sign in to GitHub first".
- Pausing notifications (`snoozeAll`) stays account-free on purpose: it only silences desktop notifications and never changes anything on GitHub.

## 0.1.5 (2026-12-04)

- Every GitHub action now names the account it was made for: the one signed in when you started it (when its confirmation opened), or the one a desktop notification was about. The backend refuses it, before changing anything locally or on GitHub, unless that is still the verified account. A stale Mark all read, from a card or one still queued, can no longer reach an account you switched to.
- Desktop notifications carry the account they are about, and their buttons act only for it. Notifications still queued for the previous account are dropped on a switch.
- A sync is bound to the verified account too: if the token changes mid-sync, nothing more is fetched, and the new account is checked (and the old account's data cleared) first.
- Marking a CI run or another non-GitHub-thread item read works while signed out again; it only hides it locally.
- Enterprise Managed User logins (with an underscore, like `jdoe_acme`) are accepted.
- The README lists `python-gobject` (part of Omarchy's base install), used for desktop notifications.

## 0.1.4 (2026-12-04)

- Every GitHub write action (mark read, mark all read, mute, re-run, approve) is bound to the account that was verified when you clicked it. If `gh` switches to another account before the action runs, it is dropped and never reaches the other account. Until a new account has been verified, actions are refused, and nothing changes locally either.
- Actions only work on items that belong to the current account. A stale panel entry, or a desktop notification from before a switch, can't mark, mute, re-run or approve anything on the new account.
- The buttons on desktop notifications, including a summary's Mark all read, only act for the account they were shown for.

## 0.1.3 (2026-12-03)

- Desktop notifications go straight to the notification service over D-Bus. Repository names and issue and PR titles no longer appear on a command line, where other local users could read them. The Open and Mark read buttons pass a random one-time token instead of the item, and the backend accepts only `omarchy-shell` actions it built itself.
- Signing `gh` in to a different GitHub account clears the cache and starts fresh, so the previous account's items, baselines and stars never show up under the new one.
- Every GitHub request now has a hard 60-second limit, the TLS handshake included, so a stalled connection can't freeze checks.
- The state folder and its files must be private and owned by you. Pingarchy refuses to follow a symlink there and tightens loose permissions (0700 folder, 0600 files).
- Removed the test-only environment switches (`PINGARCHY_STATE_DIR`, `PINGARCHY_FAKE_FIXTURES`, `PINGARCHY_LOCK_WAIT`) and moved the fake GitHub out of the shipped backend.
- The README now spells out which token scopes are used and what the local cache keeps, and for how long.

## 0.1.2 (2026-12-03)

- The **Update** link now opens the release notes instead of updating in a terminal. Pingarchy no longer runs `omarchy plugin update --yes`, which skipped the diff and confirmation. To update, run `omarchy plugin update pl0xuee.pingarchy`, review the diff, confirm, then `omarchy restart shell`.
- A screen that is already locked when the shell starts no longer gets one GitHub check in first: the lock state now reaches the backend before polling starts.
- Lock awareness needs Omarchy 4.6 or newer. Omarchy 4.5.0 gives plugins no lock signal, so there Pingarchy keeps checking GitHub while the screen is locked, as 0.1.0 did.

## 0.1.1 (2026-12-02)

- Works with the plugin rules in Omarchy 4.5 / 4.6+: Pingarchy no longer asks for Omarchy's lock service, which third-party plugins can't use. This clears the "Needs update" badge on the plugin marketplace.
- Pauses GitHub checks while your screen is locked and refreshes as soon as you unlock. Pingarchy now reads the lock state from the bar; before, it never knew the screen was locked.

## 0.1.0 (2026-11-30)

First release.

- Bar icon with a count of what needs you; turns coral when your default branch is failing.
- Inbox: review requests, mentions, assignments, new issues and PRs on your repos, changes requested, merge conflicts, security alerts.
- CI: failing default branches and PR checks, fork runs and deployments waiting for approval, with re-run and approve.
- Activity: stars (each, daily digest, or milestones), forks, followers, sponsors, releases, with a 30-day star sparkline.
- Repos: CI state, stars, open issues and PRs; mute a repo or just its CI.
- Per-kind Notify / Badge / Off, quiet hours, snooze, bot and draft filters.
- Desktop notifications with Open and Mark read actions; bursts roll into one summary that replaces itself.
- Uses your GitHub CLI login; the token never touches disk, argv or logs.
- Shows its version under Settings → About and offers a one-click update (footer and Settings) when a new release is out.
