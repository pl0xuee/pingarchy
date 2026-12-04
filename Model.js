.pragma library

// Pure helpers shared by Service.qml, Panel.qml and components. No QML
// imports, so tests/test_model.mjs can exercise them under node.

var PLUGIN_ID = "pl0xuee.pingarchy"
var VERSION = "0.1.19"     // keep in sync with manifest.json and backend/version.py
var REPO_URL = "https://github.com/pl0xuee/pingarchy"
var SPONSOR_URL = "https://github.com/sponsors/pl0xuee"
var NOTIFICATIONS_URL = "https://github.com/notifications"
var GLYPH = "\u{F0437}"   // nf-md-radar

// ------------------------------------------------------------------ text

var CONTROL_RE = /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u200e\u200f\u202a-\u202e\u2066-\u2069]/g

// Bounded single-line text. Every string from GitHub is attacker-controlled
// (anyone can open an issue on a public repo), so anything headed for a
// shared sink (bar tooltip) also loses < and >: no tag can form.
function sanitizeText(value, maxLen) {
  var limit = maxLen === undefined ? 240 : maxLen
  var text = value === undefined || value === null ? "" : String(value)
  text = text.replace(/[\r\n\t]+/g, " ").replace(CONTROL_RE, "")
  text = text.replace(/</g, "\u2039").replace(/>/g, "\u203a")
  text = text.trim()
  if (text.length > limit) text = text.substring(0, Math.max(0, limit - 1)) + "\u2026"
  return text
}

// Display text for PlainText sinks: bounded and single-line, glyphs kept.
function plain(value, maxLen) {
  var limit = maxLen === undefined ? 300 : maxLen
  var text = value === undefined || value === null ? "" : String(value)
  text = text.replace(/[\r\n\t]+/g, " ").replace(CONTROL_RE, "").trim()
  if (text.length > limit) text = text.substring(0, Math.max(0, limit - 1)) + "\u2026"
  return text
}

// Omarchy toasts decode entities (up to three passes), then escape, then put
// back <b>/<i>/<u>/<s>/<em>/<strong>/<br>/<a href>, then linkify bare URLs
// (see notifications/Markup.js). Escaping with &lt; would decode straight back
// into a live tag, so the body never carries markup characters at all:
// < and > become ‹ ›, an entity-shaped "&name;" gets a word joiner after the
// "&" so no decode pass matches it, and "://" is broken so no URL in a title
// becomes clickable. The result renders as exactly the text GitHub sent.
function escapeBody(value, maxLen) {
  var text = plain(value, maxLen === undefined ? 200 : maxLen)
  return text.replace(/</g, "\u2039").replace(/>/g, "\u203a")
             .replace(/&(?=#?[A-Za-z0-9]+;)/g, "&\u2060")
             .replace(/:\/\//g, ":\u2060//")
}

// "%1 of %2" placeholder fill, independent of QML's String.prototype.arg.
function fmt(template) {
  var args = arguments
  return String(template === undefined || template === null ? "" : template).replace(/%([1-9])/g, function(m, n) {
    var i = Number(n)
    return i < args.length ? String(args[i]) : m
  })
}

// ------------------------------------------------------------------ urls

var GITHUB_URL_RE = /^https:\/\/github\.com\/[A-Za-z0-9_.\-]+(?:\/[A-Za-z0-9_.\-]+)*(?:\/(?:issues|pull|discussions|actions\/runs|releases)\/[0-9]+)?\/?(?:#[A-Za-z0-9_\-]+)?$/

// Only github.com pages and the sponsor page are ever opened.
function safeUrl(url) {
  var s = String(url || "")
  if (s.length > 400) return ""
  if (s === SPONSOR_URL || s === REPO_URL || s === NOTIFICATIONS_URL) return s
  if (s.indexOf("..") !== -1 || s.indexOf("@") !== -1) return ""
  return GITHUB_URL_RE.test(s) ? s : ""
}

var REPO_RE = /^[A-Za-z0-9_.\-]{1,39}\/[A-Za-z0-9_.\-]{1,100}$/
function validRepo(name) { return REPO_RE.test(String(name || "")) }

// ------------------------------------------------------------------ kinds

var LEVELS = ["notify", "badge", "off"]

// Mirrors docs/PROTOCOL.md "Kind" table.
var DEFAULT_LEVELS = {
  review_requested: "notify", mention: "notify", assign: "notify",
  issue_opened: "notify", pr_opened: "notify", comment: "badge",
  changes_requested: "notify", merge_conflict: "notify", pr_approved: "notify",
  ci_failed_default: "notify", ci_failed_pr: "notify", ci_recovered: "notify",
  workflow_approval: "notify", deployment_approval: "notify",
  security_alert: "notify",
  release: "off", discussion: "badge", star: "badge", fork: "badge", follower: "badge",
  sponsor_new: "notify", sponsor_cancel: "badge", sponsor_tier: "notify", milestone: "notify",
  system: "notify"
}

// Settings tab layout: groups of kinds with a label key each.
var SETTING_GROUPS = [
  { key: "needsYou", kinds: ["review_requested", "mention", "assign", "issue_opened", "pr_opened", "comment",
                             "changes_requested", "merge_conflict", "pr_approved"] },
  { key: "ci", kinds: ["ci_failed_default", "ci_failed_pr", "ci_recovered", "workflow_approval", "deployment_approval"] },
  { key: "security", kinds: ["security_alert"] },
  { key: "activity", kinds: ["star", "milestone", "fork", "follower", "sponsor_new", "sponsor_cancel", "sponsor_tier",
                             "release", "discussion"] }
]

var KIND_GLYPH = {
  review_requested: "\uF407",   // nf-oct-git_pull_request
  mention: "\uF486",            // nf-oct-mention
  assign: "\u{F0004}",          // nf-md-account
  issue_opened: "\uF41B",       // nf-oct-issue_opened
  pr_opened: "\uF407",
  comment: "\uF41F",            // nf-oct-comment
  changes_requested: "\uF41F",
  merge_conflict: "\uF419",     // nf-oct-git_merge
  pr_approved: "\u{F05E0}",     // nf-md-check_circle
  ci_failed_default: "\u{F0159}", // nf-md-close_circle
  ci_failed_pr: "\u{F0159}",
  ci_recovered: "\u{F05E0}",
  workflow_approval: "\u{F051F}", // nf-md-timer_sand
  deployment_approval: "\u{F051F}",
  security_alert: "\u{F0565}",  // nf-md-shield_check (shield)
  release: "\uF412",            // nf-oct-tag
  discussion: "\uF442",         // nf-oct-comment_discussion
  star: "\u{F04CE}",            // nf-md-star
  fork: "\uF402",               // nf-oct-repo_forked
  follower: "\u{F0014}",        // nf-md-account_plus
  sponsor_new: "\u{F02D1}",     // nf-md-heart
  sponsor_cancel: "\u{F02D5}",  // nf-md-heart_broken
  sponsor_tier: "\u{F02D1}",
  milestone: "\u{F0538}",       // nf-md-trophy
  system: "\u{F0026}"           // nf-md-alert
}

function kindGlyph(kind) { return KIND_GLYPH[kind] || GLYPH }

// Tone name for a row: picked by ThemePalette.tone().
function itemTone(item) {
  if (!item) return "dim"
  var k = String(item.kind || "")
  if (item.severity === "error" || k === "ci_failed_default" || k === "ci_failed_pr" || k === "security_alert") return "danger"
  if (k === "workflow_approval" || k === "deployment_approval" || k === "merge_conflict" || k === "changes_requested" || item.severity === "warn") return "warning"
  if (k === "ci_recovered" || k === "pr_approved" || item.severity === "good") return "success"
  if (k === "star" || k === "milestone") return "star"
  if (k === "sponsor_new" || k === "sponsor_tier") return "sponsor"
  if (k === "review_requested" || k === "issue_opened" || k === "pr_opened") return "accent"
  return "dim"
}

function levelFor(levels, kind) {
  var v = levels ? levels[kind] : undefined
  return LEVELS.indexOf(v) !== -1 ? v : (DEFAULT_LEVELS[kind] || "badge")
}

// ------------------------------------------------------------------ config

function _int(v, lo, hi, dflt) {
  var n = Number(v)
  if (!isFinite(n)) return dflt
  return Math.max(lo, Math.min(hi, Math.round(n)))
}

function _time(v, dflt) {
  var s = String(v === undefined || v === null ? "" : v)
  return /^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(s) ? s : dflt
}

function _list(v, max, re) {
  if (!Array.isArray(v)) return []
  var out = []
  for (var i = 0; i < v.length && out.length < max; i++) {
    var s = String(v[i] || "").trim()
    if (s !== "" && (!re || re.test(s)) && out.indexOf(s) === -1) out.push(s)
  }
  return out
}

var LOGIN_RE = /^[A-Za-z0-9](?:[A-Za-z0-9\-]{0,38})(?:\[bot\])?$/
var DEFAULT_BOTS = ["dependabot[bot]", "renovate[bot]", "github-actions[bot]"]

// Widget settings (shell.json entry) -> backend Config (docs/PROTOCOL.md).
function buildConfig(settings) {
  var s = settings || {}
  var levels = {}
  var src = s.levels && typeof s.levels === "object" ? s.levels : {}
  for (var k in DEFAULT_LEVELS) levels[k] = levelFor(src, k)
  var starMode = ["each", "digest", "milestones", "off"].indexOf(s.starMode) !== -1 ? s.starMode : "digest"
  var extraBots = _list(s.botLogins, 50, LOGIN_RE)
  var bots = DEFAULT_BOTS.slice()
  for (var i = 0; i < extraBots.length; i++) if (bots.indexOf(extraBots[i]) === -1) bots.push(extraBots[i])
  return {
    desktopNotifications: s.desktopNotifications !== false,
    notificationDetails: s.notificationDetails === true,
    levels: levels,
    quietHoursEnabled: s.quietHoursEnabled === true,
    quietHoursStart: _time(s.quietHoursStart, "22:00"),
    quietHoursEnd: _time(s.quietHoursEnd, "08:00"),
    quietHoursAllowUrgent: s.quietHoursAllowUrgent === true,
    pollIntervalSec: _int(s.pollIntervalSec, 60, 3600, 60),
    ciRepoActivityDays: _int(s.ciRepoActivityDays, 1, 365, 30),
    ignoreBots: s.ignoreBots !== false,
    botLogins: bots,
    ignoreDrafts: s.ignoreDrafts === true,
    starMode: starMode,
    starDigestHours: _int(s.starDigestHours, 1, 168, 24),
    mutedRepos: _list(s.mutedRepos, 500, REPO_RE),
    mutedCiRepos: _list(s.mutedCiRepos, 500, REPO_RE),
    excludeOrgs: _list(s.excludeOrgs, 100, LOGIN_RE),
    onlyOrgs: _list(s.onlyOrgs, 100, LOGIN_RE),
    githubStatusCheck: s.githubStatusCheck === true
  }
}

// Quiet-hours editor: step "HH:MM" by minutes, wrapping the day.
function stepTime(value, minutes) {
  var t = _time(value, "22:00").split(":")
  var total = (Number(t[0]) * 60 + Number(t[1]) + minutes) % 1440
  if (total < 0) total += 1440
  var h = Math.floor(total / 60), m = total % 60
  return (h < 10 ? "0" : "") + h + ":" + (m < 10 ? "0" : "") + m
}

function toggledInList(list, value) {
  var out = Array.isArray(list) ? list.slice() : []
  var i = out.indexOf(value)
  if (i === -1) out.push(value)
  else out.splice(i, 1)
  return out
}

// ------------------------------------------------------------------ state

// One of: starting, error, signin, offline, snoozed, urgent, needs, clear.
function iconState(snap, backend) {
  var b = backend || {}
  if (b.failed) return "error"
  if (!snap) return "starting"
  var auth = snap.auth || {}
  if (auth.state === "signed_out" || auth.state === "no_token") return "signin"
  var counts = snap.counts || {}
  var quiet = snap.quiet || {}
  var now = b.now || Date.now()
  var snoozed = (quiet.snoozedUntil || 0) > now || quiet.quietHours === true
  var sync = snap.sync || {}
  var offline = sync.state === "offline" || (sync.state === "error" && !sync.lastSyncAt)
  if (offline) return "offline"
  if (counts.ciDefaultFailing) return snoozed ? "snoozed" : "urgent"
  var n = attentionCount(snap)
  if (snoozed) return "snoozed"
  return n > 0 ? "needs" : "clear"
}

function attentionCount(snap) {
  if (!snap || !snap.counts) return 0
  return Math.max(0, (snap.counts.needsYou | 0) + (snap.counts.ci | 0))
}

function badgeText(n) {
  if (!(n > 0)) return ""
  return n > 99 ? "99+" : String(n)
}

// Short relative age: "now", "12m", "3h", "2d", "5w".
function shortAge(ms, now) {
  if (!(ms > 0)) return ""
  var s = Math.max(0, ((now || Date.now()) - ms) / 1000)
  if (s < 45) return "now"
  if (s < 3600) return Math.max(1, Math.round(s / 60)) + "m"
  if (s < 86400) return Math.round(s / 3600) + "h"
  if (s < 86400 * 14) return Math.round(s / 86400) + "d"
  return Math.round(s / (86400 * 7)) + "w"
}

// ------------------------------------------------------------------ lists

var INBOX_GROUPS = ["review", "assigned", "mention", "your_prs", "your_repos", "security"]

// [{ key: group, items: [...] }] in display order, empty groups dropped.
function groupItems(items, order) {
  var buckets = {}
  var list = Array.isArray(items) ? items : []
  for (var i = 0; i < list.length; i++) {
    var it = list[i]
    if (!it || typeof it.key !== "string") continue
    var g = String(it.group || "")
    if (!buckets[g]) buckets[g] = []
    buckets[g].push(it)
  }
  var out = []
  for (var j = 0; j < order.length; j++) if (buckets[order[j]]) out.push({ key: order[j], items: buckets[order[j]] })
  return out
}

// Flatten sections into list rows: headers and items, for one ListView.
function flatten(sections) {
  var rows = []
  for (var i = 0; i < sections.length; i++) {
    rows.push({ row: "header", key: "h:" + sections[i].key, group: sections[i].key })
    for (var j = 0; j < sections[i].items.length; j++) rows.push({ row: "item", key: sections[i].items[j].key, item: sections[i].items[j] })
  }
  return rows
}

// A change signature so views skip rebuilding when a snapshot changed
// nothing they show.
function signature(items) {
  var list = Array.isArray(items) ? items : []
  var parts = []
  for (var i = 0; i < list.length; i++) {
    var it = list[i] || {}
    parts.push(it.key + "|" + (it.updatedAt || 0) + "|" + (it.unread ? 1 : 0) + "|" + (it.title || "").length)
  }
  return parts.join(",")
}

// ------------------------------------------------------------------ notifications

// A notify event without details: what the backend sends when
// notificationDetails is off (backend/engine.py CARD_FIELDS). For events
// already queued when the user turns details off, so none is worded with
// what they turned off. System notices name nothing private and stay.
var CARD_FIELDS = ["key", "kind", "group", "url", "updatedAt", "severity"]
function redactNotification(data) {
  var d = data || {}
  if (d.details !== true) return d
  var items = (Array.isArray(d.items) ? d.items : []).map(function(it) {
    if (!it || typeof it !== "object") return {}
    if (it.kind === "system") return it
    var o = {}
    for (var i = 0; i < CARD_FIELDS.length; i++) if (it[CARD_FIELDS[i]] !== undefined) o[CARD_FIELDS[i]] = it[CARD_FIELDS[i]]
    return o
  })
  return Object.assign({}, d, { details: false, items: items })
}

// The text of one desktop notification. `tr` is a Translations object
// (t(key, fallback), tn(key, count, fallback)). Returns
// { headline, body, urgency, url, key } with the body already escaped.
function notificationContent(data, tr) {
  var d = data || {}
  var items = Array.isArray(d.items) ? d.items : []
  function t(key, fb) { return tr ? tr.t(key, fb) : fb }
  function tn(key, n, fb) { return tr ? tr.tn(key, n, fb) : fb }
  var urgency = d.urgent ? "critical" : "normal"
  if (d.mode === "single" && items.length === 1) {
    var it = items[0]
    // Without notificationDetails the backend sends no repository, title or
    // person, and the card says only what kind of event it was: a card can
    // stay on screen after an account switch, so it must name nothing.
    if (d.details !== true && it.kind !== "system") {
      return {
        headline: plain(t("notify.kind." + it.kind, String(it.kind || "")), 120),
        body: escapeBody(t("notify.private", "Open Pingarchy to see it"), 220),
        urgency: urgency,
        url: safeUrl(it.url),
        key: String(it.key || "")
      }
    }
    var repo = plain(it.repo, 140)
    var short = repo.indexOf("/") !== -1 ? repo.split("/")[1] : repo
    var head = t("notify.kind." + it.kind, String(it.kind || ""))
    var title = plain(it.title, 200)
    var body = title
    if (it.actor) body = fmt(t("notify.byActor", "%1 · %2"), title, plain(it.actor, 39))
    if (it.detail) body = body + " · " + plain(it.detail, 120)
    return {
      headline: plain((short ? short + " · " : "") + head, 120),
      body: escapeBody(body, 220),
      urgency: urgency,
      url: safeUrl(it.url),
      key: String(it.key || "")
    }
  }
  var total = d.total | 0
  var counts = d.counts || {}
  var parts = []
  var kinds = Object.keys(counts).sort(function(a, b) { return (counts[b] | 0) - (counts[a] | 0) })
  for (var i = 0; i < kinds.length && parts.length < 4; i++) {
    var n = counts[kinds[i]] | 0
    if (n > 0) parts.push(fmt(tn("notify.count." + kinds[i], n, "%1 " + kinds[i]), n))
  }
  var headline = d.mode === "away"
    ? fmt(tn("notify.away", total, "While you were away: %1 new"), total)
    : fmt(tn("notify.summary", total, "%1 new things"), total)
  return { headline: plain(headline, 120), body: escapeBody(parts.join(" · "), 220), urgency: urgency, url: "", key: "" }
}

// ------------------------------------------------------------------ theme

function luminance(color) {
  var r, g, b
  if (typeof color === "string") {
    var hex = color.replace("#", "")
    if (hex.length === 8) hex = hex.substring(2)
    if (hex.length !== 6) return 0
    r = parseInt(hex.substring(0, 2), 16) / 255
    g = parseInt(hex.substring(2, 4), 16) / 255
    b = parseInt(hex.substring(4, 6), 16) / 255
  } else if (color) {
    r = Number(color.r); g = Number(color.g); b = Number(color.b)
  } else {
    return 0
  }
  function lin(c) { return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4) }
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
}

function isLightColor(color) { return luminance(color) > 0.45 }

// Parse `green = "#7fb894"` style lines out of an Omarchy colors.toml.
function parseThemeColor(text, key) {
  if (!text || !/^[a-z0-9_]+$/.test(key)) return ""
  var re = new RegExp("^\\s*" + key + "\\s*=\\s*[\"']?(#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?)[\"']?\\s*(?:#.*)?$", "m")
  var m = re.exec(String(text))
  return m ? m[1] : ""
}

// Polyline points for a sparkline of `values` in a w×h box.
function sparkPoints(values, w, h) {
  var v = Array.isArray(values) ? values : []
  if (v.length < 2 || !(w > 0) || !(h > 0)) return []
  var lo = Infinity, hi = -Infinity
  for (var i = 0; i < v.length; i++) { var n = Number(v[i]) || 0; if (n < lo) lo = n; if (n > hi) hi = n }
  var span = hi - lo
  var pts = []
  for (var j = 0; j < v.length; j++) {
    var x = (j / (v.length - 1)) * w
    var y = span > 0 ? h - 1 - ((Number(v[j]) || 0) - lo) / span * (h - 2) : h / 2
    pts.push({ x: x, y: y })
  }
  return pts
}

// ------------------------------------------------------------------ glance

var CI_RANK = { failing: 0, running: 1, passing: 2, none: 3 }

// CI summary across live (non-archived) repos, worst first.
// mutedCi: repos whose CI is muted count as "none".
function ciGlance(repos, mutedCi) {
  var muted = Array.isArray(mutedCi) ? mutedCi : []
  var out = { failing: 0, running: 0, passing: 0, none: 0, watched: [] }
  var list = Array.isArray(repos) ? repos : []
  for (var i = 0; i < list.length; i++) {
    var r = list[i]
    if (!r || r.archived || !validRepo(r.name)) continue
    var ci = muted.indexOf(r.name) !== -1 ? "none" : String(r.ci || "none")
    if (!(ci in CI_RANK)) ci = "none"
    out[ci] += 1
    if (ci !== "none") out.watched.push({ name: r.name, ci: ci, pushedAt: Number(r.pushedAt) || 0 })
  }
  out.watched.sort(function(a, b) { return CI_RANK[a.ci] - CI_RANK[b.ci] || b.pushedAt - a.pushedAt })
  return out
}

// Most-starred live repos, ties broken by recent pushes.
function topRepos(repos, n) {
  var list = (Array.isArray(repos) ? repos : []).filter(function(r) {
    return r && !r.archived && validRepo(r.name) && (Number(r.stars) || 0) > 0
  })
  list.sort(function(a, b) { return (Number(b.stars) || 0) - (Number(a.stars) || 0) || (Number(b.pushedAt) || 0) - (Number(a.pushedAt) || 0) })
  return list.slice(0, Math.max(0, n | 0))
}

function repoShort(name) {
  var s = plain(name, 140)
  var i = s.indexOf("/")
  return i === -1 ? s : s.slice(i + 1)
}
