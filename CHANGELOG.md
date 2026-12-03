# Changelog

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
