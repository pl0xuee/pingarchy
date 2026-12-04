# Pingarchy

[![Sponsor](https://img.shields.io/badge/Sponsor-pl0xuee-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/pl0xuee)

GitHub, in your Omarchy bar. Pingarchy watches your repositories and tells you when something needs you: a review request, a new issue, a failing default branch, a fork run waiting for approval. It also keeps you in the loop on stars, forks, followers and sponsors. It follows your Omarchy theme live, and every action works from the keyboard.

![Pingarchy](preview.png)

## What it watches

| Tab | What shows up |
|---|---|
| **Inbox** | Review requests, mentions, assignments, new issues and pull requests on your repos, changes requested and merge conflicts on your PRs, security alerts |
| **CI** | Failing default branches, failing checks on your PRs, recovered builds, fork runs and deployments waiting for approval |
| **Activity** | Stars (each, as a daily digest, or only milestones), forks, new followers, sponsors, releases, plus a 30-day star sparkline |
| **Repos** | Every repo you own with its CI state, stars and open issues/PRs; mute a whole repo or just its CI |
| **Settings** | Notify / Badge / Off for every kind of event, quiet hours, filters |

The bar icon shows a count of what needs you and turns coral when a default branch is failing. Hover it for a summary; middle-click refreshes; right-click snoozes notifications for an hour.

## Requirements

- Omarchy 4.5 or newer
- The GitHub CLI, signed in: `gh auth login` (Pingarchy offers to run this for you)
- Python 3.11+ (ships with Omarchy)
- `python-gobject`, for desktop notifications (part of Omarchy's base install)

No other packages. Apart from `python-gobject`, the backend uses only the Python standard library.

## Install

```sh
omarchy plugin add https://github.com/pl0xuee/pingarchy.git --enable
```

### Updating

When a new release is out, an **Update** link appears in the panel footer and under Settings → About. It opens the release notes. To update, run this, review the diff it shows, and confirm:

```
omarchy plugin update pl0xuee.pingarchy
omarchy restart shell
```

The shell restart loads the new code (Qt caches compiled QML, so a plugin rescan is not enough). `omarchy plugin update` installs the repository's current `main`, which can be newer than the release you read about.

## Remove

```sh
omarchy plugin remove pl0xuee.pingarchy
rm -rf ~/.local/state/pingarchy   # optional: cached data and logs
```

Pingarchy never edits your Omarchy, Hyprland or `gh` configuration, so nothing else needs undoing. Your GitHub sign-in stays with the GitHub CLI.

## Keys

| Key | Action |
|---|---|
| `j` / `k` | Move |
| `1`–`5`, `h` / `l` on the tabs | Switch tab |
| `Enter` / `o` | Open on GitHub (marks the notification read; the hint says `open + read`) |
| `m` | Mark read / dismiss |
| `s` / `S` | Snooze the item for 1 hour / 1 day |
| `x` | Mute the thread on GitHub and mark it read (asks first) |
| `R` | Re-run failed jobs (asks first) |
| `a` | Approve a fork's workflow run (asks first) |
| `M` | Mute the repository in Pingarchy (asks first) |
| `A` | Mark everything read (asks first) |
| `z` / `Z` | Snooze notifications for 1 hour / 8 hours, or resume |
| `r` | Refresh now |
| `g` | Open github.com/notifications |
| `Esc` | Close |

In Settings, `h` / `l` change a value in place and `Enter` toggles.

### From scripts and keybindings

```sh
omarchy-shell shell toggle pl0xuee.pingarchy     # open or close the panel
omarchy-shell pl0xuee.pingarchy status           # JSON: state, counts, last sync
omarchy-shell pl0xuee.pingarchy refresh
omarchy-shell pl0xuee.pingarchy snoozeAll 60     # minutes; 0 resumes
```

## Notifications

Anything set to **Notify** pops up as an Omarchy notification with **Open** (**Open and mark read** for a GitHub notification) and **Mark read** buttons. They act on the item as the card shows it: Pingarchy checks GitHub right before, and if it has new activity since, it stays unread. Summaries only have **Open panel**; **Mark all read** in the panel marks exactly the notifications it counts, and asks first. Pingarchy is careful not to be noisy:

- The first sync, and any repo seen for the first time, only records what exists. No backlog flood.
- Each event notifies once, ever, even across restarts.
- More than three events at once roll into one summary, and a new summary replaces the old one instead of stacking.
- A CI failure that is re-run and passes within two minutes never notifies.
- During quiet hours, notifications are held and shown as one "while you were away" summary afterwards.
- Notifications belong to the GitHub account they are about. They are not kept in Omarchy's notification history (the panel keeps everything), so Do Not Disturb skips them instead of filing them. Cards always time out on their own, after 8 seconds (30 for a failing default branch or a security alert), instead of waiting to be dismissed. When you switch `gh` to another account, the previous account's cards still on screen are blanked and closed, and nothing held or still on its way for it is shown. During Do Not Disturb or a fullscreen window, Omarchy freezes cards already on screen, and while you have its notification list open it pauses their timeout, so a card can stay a little longer.
- Cards say only what happened, like **Review requested** or **Checks failed**, with no repository, title or person, so a card that lingers after an account switch shows nothing of that account. Turn on **Show details in notifications** in the settings to put the repository, title and person on cards; a card can then keep showing them in the cases above until you dismiss it or close the list. Turning it off again takes down cards still showing them, and a notification still waiting to be shown is shown without them. Turning notifications off, snoozing or quiet hours also apply to notifications still waiting, and so does muting a repository or turning a kind of event down from Notify. Turning notifications or details off takes effect at once. The setting reads "Applying…" until Pingarchy has taken down the cards that showed details.
- Bots such as Dependabot and Renovate are ignored by default. Like GitHub itself, Pingarchy does not notify you about your own comments and issues.

## Privacy and network use

- Pingarchy reads your token from `gh auth token` (or, if `gh` is not signed in, the `GH_TOKEN` / `GITHUB_TOKEN` environment variables) and keeps it in memory only. It uses whatever scopes that token has: the default `gh` token can read and write your repositories, but Pingarchy only reads, plus the write actions listed below that you trigger yourself. If a feature needs a scope the token lacks, the panel says which one. It is never written to disk, logs or process arguments, and it is only ever sent to `https://api.github.com`. Every 6 hours Pingarchy also checks the latest release of `pl0xuee/pingarchy` there, to offer updates.
- While running, it polls GitHub in the background: notifications every 60 s by default (respecting GitHub's `X-Poll-Interval`, and free when nothing changed), and CI and repository stats less often. It uses a small part of your 5,000 requests/hour API budget; the panel footer shows what is left.
- State lives in `~/.local/state/pingarchy/`, private to your user (0700, files 0600): a SQLite cache and a size-capped log. The cache holds names, titles and stats of the repositories, pull requests, issues and runs you are notified about, private ones included, for up to 30 days, plus cached API responses. The log records repository names but never the token. If the token changes to a different GitHub account, the cache is cleared. Delete that folder to start fresh.
- The only write actions are the ones you trigger: mark read, mute thread, re-run failed jobs, approve a run. The destructive ones ask first. Each one is sent within 20 seconds of when you trigger it or not at all, and the panel always tells you how it ended.

## Troubleshooting

- **"Connect your GitHub account"**: run `gh auth status`. Pingarchy needs the `repo` and `read:org` scopes; `workflow` is needed to re-run or approve runs.
- **"The background service stopped"**: see `~/.local/state/pingarchy/daemon.log`, then press **Restart service**.
- **Missing sponsors data**: run `gh auth refresh -s read:user`.

## Development

```sh
scripts/verify.sh               # all tests and checks
scripts/dev-sync.sh             # copy the working tree into ~/.config/omarchy/plugins
scripts/dev-sync.sh --restart   # same, then restart the shell (QML edits need it)
```

The shell and backend talk over newline-delimited JSON; the contract is in [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Support

If Pingarchy saves you from a red main branch, consider [sponsoring](https://github.com/sponsors/pl0xuee). Stars help too.

## License

MIT
