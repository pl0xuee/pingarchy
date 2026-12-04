// Unit tests for Model.js (a QML .pragma library), run with plain node:
//   node --test tests/
// Model.js is evaluated in a vm context; Omarchy's own notification Markup.js
// is loaded the same way when present, so body escaping is checked against
// the real renderer rather than our idea of it.
import { test } from "node:test"
import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import vm from "node:vm"
import { fileURLToPath } from "node:url"

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, "..")

function loadLibrary(file, extra = {}) {
  let src = fs.readFileSync(file, "utf8")
  src = src.replace(/^\.pragma library\s*$/m, "").replace(/^\.import .*$/gm, "")
  const ctx = vm.createContext({ ...extra })
  vm.runInContext(src, ctx, { filename: file })
  return ctx
}

// Values from the vm realm have foreign prototypes; compare as JSON.
const jeq = (a, b) => assert.deepEqual(JSON.parse(JSON.stringify(a)), JSON.parse(JSON.stringify(b)))

const M = loadLibrary(path.join(root, "Model.js"))

const MARKUP_DIR = "/usr/share/omarchy/shell/plugins/notifications"
const haveMarkup = fs.existsSync(path.join(MARKUP_DIR, "Markup.js")) && fs.existsSync(path.join(MARKUP_DIR, "Security.js"))
const Markup = haveMarkup
  ? loadLibrary(path.join(MARKUP_DIR, "Markup.js"), { Security: loadLibrary(path.join(MARKUP_DIR, "Security.js")) })
  : null

const HOSTILE = [
  "<b>bold</b>",
  "<a href=\"https://evil.example\">click</a>",
  "&lt;b&gt;bold&lt;/b&gt;",
  "&amp;lt;b&amp;gt;double&amp;lt;/b&amp;gt;",
  "&amp;amp;lt;i&amp;amp;gt;triple",
  "&#60;u&#62;numeric&#60;/u&#62;",
  "&#x3c;s&#x3e;hex",
  "see https://evil.example/login now",
  "<br/>line<br>break",
  "<img src=x onerror=alert(1)>",
  "<strong>x</strong><em>y</em>",
  "‮evil‬ rtl \u0007bell",
]

test("escapeBody never yields markup in Omarchy's renderer", { skip: !haveMarkup && "Omarchy Markup.js not installed" }, () => {
  for (const input of HOSTILE) {
    const out = Markup.render(M.escapeBody(input, 400))
    assert.ok(!/<(?!br\/>)[a-z\/]/i.test(out.replace(/<br\/>/g, "")), `markup leaked for ${JSON.stringify(input)}: ${out}`)
    assert.ok(!/<a\b/i.test(out) && !/https?:\/\//.test(out), `link leaked for ${JSON.stringify(input)}: ${out}`)
    assert.ok(!out.includes("<br/>"), `line break leaked for ${JSON.stringify(input)}: ${out}`)
  }
})

test("escapeBody keeps ordinary text readable", () => {
  assert.equal(M.escapeBody("Fix crash when path has spaces"), "Fix crash when path has spaces")
  assert.equal(M.escapeBody("Tom & Jerry"), "Tom & Jerry")
  assert.equal(M.escapeBody("a < b"), "a ‹ b")
  if (haveMarkup) {
    const shown = Markup.oneLine(M.escapeBody("&lt;b&gt; & <i>")).replace(/⁠/g, "")
    assert.equal(shown, "&lt;b&gt; & ‹i›")
  }
})

test("plain and sanitizeText strip controls, bidi overrides and newlines", () => {
  assert.equal(M.plain("a\nb\tc\u0007d‮e"), "a b cde")
  assert.equal(M.sanitizeText("<b>x</b>"), "‹b›x‹/b›")
  assert.equal(M.plain("x".repeat(20), 10).length, 10)
  assert.ok(M.plain("x".repeat(20), 10).endsWith("…"))
  assert.equal(M.plain(null), "")
  assert.equal(M.plain(undefined), "")
})

test("fmt fills placeholders without String.arg", () => {
  assert.equal(M.fmt("%1 of %2", 3, 5), "3 of 5")
  assert.equal(M.fmt("%2-%1", "a", "b"), "b-a")
  assert.equal(M.fmt("%1 and %3", "x"), "x and %3")
  assert.equal(M.fmt("100%", 1), "100%")
  assert.equal(M.fmt("%1", "%2", "nope"), "%2")
})

test("safeUrl only allows github.com pages and our own links", () => {
  const ok = [
    "https://github.com/pl0xuee/kvistcode",
    "https://github.com/pl0xuee/kvistcode/pull/142",
    "https://github.com/pl0xuee/kvistcode/issues/7#issuecomment-123",
    "https://github.com/pl0xuee/kvistcode/actions/runs/123456",
    "https://github.com/sponsors/pl0xuee",
    "https://github.com/notifications",
  ]
  const bad = [
    "http://github.com/a/b", "https://github.com.evil.example/a", "https://evil.example/github.com/a",
    "https://github.com/a/../../evil", "https://user@github.com/a", "javascript:alert(1)",
    "file:///etc/passwd", "https://github.com/a/b?x=1", "https://github.com/a b", "",
    "https://github.com/" + "a".repeat(500),
  ]
  for (const u of ok) assert.equal(M.safeUrl(u), u, u)
  for (const u of bad) assert.equal(M.safeUrl(u), "", u)
})

test("validRepo", () => {
  assert.ok(M.validRepo("pl0xuee/pingarchy"))
  assert.ok(!M.validRepo("pl0xuee"))
  assert.ok(!M.validRepo("a/b/c"))
  assert.ok(!M.validRepo("a/b c"))
  assert.ok(!M.validRepo(null))
})

test("buildConfig clamps and validates everything", () => {
  const c = M.buildConfig({
    pollIntervalSec: 5, ciRepoActivityDays: 9999, quietHoursStart: "25:00", quietHoursEnd: "07:30",
    starMode: "bogus", levels: { mention: "off", comment: "loud", nope: "notify" },
    mutedRepos: ["ok/repo", "bad repo", "ok/repo", 7], botLogins: ["my-bot[bot]", "bad login!"],
    desktopNotifications: false, notificationDetails: "yes",
  })
  assert.equal(c.pollIntervalSec, 60)
  assert.equal(c.ciRepoActivityDays, 365)
  assert.equal(c.quietHoursStart, "22:00")
  assert.equal(c.quietHoursEnd, "07:30")
  assert.equal(c.starMode, "digest")
  assert.equal(c.levels.mention, "off")
  assert.equal(c.levels.comment, "badge")
  assert.equal(c.levels.nope, undefined)
  jeq([...c.mutedRepos], ["ok/repo"])
  assert.ok(c.botLogins.includes("my-bot[bot]"))
  assert.ok(c.botLogins.includes("dependabot[bot]"))
  assert.ok(!c.botLogins.includes("bad login!"))
  assert.equal(c.desktopNotifications, false)
  assert.equal(c.notificationDetails, false)
  assert.equal(M.buildConfig({ notificationDetails: true }).notificationDetails, true)
  const d = M.buildConfig(undefined)
  assert.equal(d.desktopNotifications, true)
  assert.equal(d.notificationDetails, false)
  assert.equal(d.ignoreBots, true)
  assert.equal(Object.keys(d.levels).length, Object.keys(M.DEFAULT_LEVELS).length)
})

test("every kind has a setting row and a glyph", () => {
  const inGroups = M.SETTING_GROUPS.flatMap(g => g.kinds)
  for (const k of Object.keys(M.DEFAULT_LEVELS)) {
    if (k === "system") continue
    assert.ok(inGroups.includes(k), `kind ${k} missing from SETTING_GROUPS`)
    assert.ok(M.KIND_GLYPH[k], `kind ${k} missing a glyph`)
  }
  assert.equal(new Set(inGroups).size, inGroups.length)
})

test("stepTime wraps the day", () => {
  assert.equal(M.stepTime("23:45", 30), "00:15")
  assert.equal(M.stepTime("00:00", -30), "23:30")
  assert.equal(M.stepTime("bad", 0), "22:00")
  assert.equal(M.stepTime("08:00", 0), "08:00")
})

test("toggledInList adds and removes without mutating", () => {
  const a = ["x"]
  jeq([...M.toggledInList(a, "y")], ["x", "y"])
  jeq([...M.toggledInList(a, "x")], [])
  jeq(a, ["x"])
  jeq([...M.toggledInList(null, "x")], ["x"])
})

test("iconState priorities", () => {
  const now = 1_000_000
  const base = { auth: { state: "ok" }, sync: { state: "idle", lastSyncAt: 1 }, quiet: {}, counts: { needsYou: 0, ci: 0 } }
  const s = (patch) => ({ ...base, ...patch })
  assert.equal(M.iconState(null, {}), "starting")
  assert.equal(M.iconState(base, { failed: true }), "error")
  assert.equal(M.iconState(s({ auth: { state: "signed_out" } }), { now }), "signin")
  assert.equal(M.iconState(s({ auth: { state: "no_token" } }), { now }), "signin")
  assert.equal(M.iconState(s({ sync: { state: "offline", lastSyncAt: 1 } }), { now }), "offline")
  assert.equal(M.iconState(s({ sync: { state: "error", lastSyncAt: 0 } }), { now }), "offline")
  assert.equal(M.iconState(s({ sync: { state: "error", lastSyncAt: 5 } }), { now }), "clear")
  assert.equal(M.iconState(s({ counts: { needsYou: 2, ci: 0 } }), { now }), "needs")
  assert.equal(M.iconState(s({ counts: { needsYou: 0, ci: 1, ciDefaultFailing: true } }), { now }), "urgent")
  assert.equal(M.iconState(s({ counts: { needsYou: 2 }, quiet: { snoozedUntil: now + 1 } }), { now }), "snoozed")
  assert.equal(M.iconState(s({ counts: { needsYou: 2 }, quiet: { snoozedUntil: now - 1 } }), { now }), "needs")
  assert.equal(M.iconState(s({ counts: { needsYou: 0 }, quiet: { quietHours: true } }), { now }), "snoozed")
})

test("badgeText and shortAge", () => {
  assert.equal(M.badgeText(0), "")
  assert.equal(M.badgeText(-3), "")
  assert.equal(M.badgeText(7), "7")
  assert.equal(M.badgeText(100), "99+")
  const now = 10 * 86400 * 1000 * 30
  assert.equal(M.shortAge(0, now), "")
  assert.equal(M.shortAge(now - 10_000, now), "now")
  assert.equal(M.shortAge(now - 5 * 60_000, now), "5m")
  assert.equal(M.shortAge(now - 3 * 3600_000, now), "3h")
  assert.equal(M.shortAge(now - 2 * 86400_000, now), "2d")
  assert.equal(M.shortAge(now - 30 * 86400_000, now), "4w")
  assert.equal(M.shortAge(now + 60_000, now), "now")
})

test("groupItems and flatten keep order and drop junk", () => {
  const items = [
    { key: "a", group: "mention" }, { key: "b", group: "review" }, { key: "c", group: "review" },
    { key: "d", group: "unknown" }, null, { group: "review" },
  ]
  const sections = M.groupItems(items, M.INBOX_GROUPS)
  jeq(sections.map(s => s.key), ["review", "mention"])
  jeq(sections[0].items.map(i => i.key), ["b", "c"])
  const rows = M.flatten(sections)
  jeq(rows.map(r => r.row + ":" + r.key), ["header:h:review", "item:b", "item:c", "header:h:mention", "item:a"])
  jeq([...M.groupItems(undefined, M.INBOX_GROUPS)], [])
})

test("notificationContent single, summary and away", () => {
  const tr = { t: (k, fb) => fb, tn: (k, n, fb) => fb }
  const single = M.notificationContent({ mode: "single", urgent: true, details: true, items: [{
    key: "notif:1", kind: "review_requested", repo: "pl0xuee/kvistcode", title: "<b>Add</b> thing",
    actor: "mira", url: "https://github.com/pl0xuee/kvistcode/pull/1" }] }, tr)
  assert.equal(single.headline, "kvistcode · review_requested")
  assert.equal(single.urgency, "critical")
  assert.equal(single.url, "https://github.com/pl0xuee/kvistcode/pull/1")
  assert.ok(!single.body.includes("<"))
  assert.ok(single.body.includes("mira"))
  const evil = M.notificationContent({ mode: "single", details: true, items: [{ key: "k:1", kind: "mention", repo: "a/b", title: "x", url: "https://evil.example" }] }, tr)
  assert.equal(evil.url, "")
  const summary = M.notificationContent({ mode: "summary", total: 5, counts: { star: 3, fork: 2 } }, tr)
  assert.equal(summary.headline, "5 new things")
  assert.equal(summary.body, "3 star · 2 fork")
  assert.equal(summary.urgency, "normal")
  const away = M.notificationContent({ mode: "away", total: 2, counts: { mention: 2 } }, tr)
  assert.ok(away.headline.startsWith("While you were away"))
})

test("notificationContent names nothing unless details are on", () => {
  const tr = { t: (k, fb) => fb, tn: (k, n, fb) => fb }
  const item = { key: "notif:1", kind: "review_requested", repo: "acme/hidden", title: "Secret plan",
    actor: "mira", detail: "private", url: "https://github.com/acme/hidden/pull/1" }
  for (const data of [{ mode: "single", items: [item] }, { mode: "single", details: false, items: [item] },
                      { mode: "single", details: "yes", items: [item] }]) {
    const c = M.notificationContent(data, tr)
    assert.equal(c.headline, "review_requested")
    assert.equal(c.body, "Open Pingarchy to see it")
    for (const s of ["hidden", "Secret", "mira", "private"]) assert.ok(!(c.headline + c.body).includes(s), s)
    // the buttons still act on the item
    assert.equal(c.key, "notif:1")
    assert.equal(c.url, "https://github.com/acme/hidden/pull/1")
  }
  const urgent = M.notificationContent({ mode: "single", urgent: true, items: [{ key: "ci:1", kind: "security_alert" }] }, tr)
  assert.equal(urgent.urgency, "critical")
  // system notices name nothing private and keep their text
  const sys = M.notificationContent({ mode: "single", items: [{ key: "system:signed_out", kind: "system",
    title: "Signed out of GitHub", url: "https://github.com/login" }] }, tr)
  assert.equal(sys.body, "Signed out of GitHub")
  const on = M.notificationContent({ mode: "single", details: true, items: [item] }, tr)
  assert.equal(on.headline, "hidden · review_requested")
  assert.ok(on.body.includes("Secret plan"))
})

test("redactNotification strips what details-off cards must not carry", () => {
  const tr = { t: (k, fb) => fb, tn: (k, n, fb) => fb }
  const item = { key: "notif:1", kind: "mention", group: "mention", repo: "acme/hidden", number: 4, title: "Secret plan",
    actor: "mira", detail: "private", url: "https://github.com/acme/hidden/issues/4", updatedAt: 9, severity: "warn",
    threadId: 1, runId: 0 }
  const sys = { key: "system:signed_out", kind: "system", title: "Signed out of GitHub", detail: "signed_out" }
  const data = { mode: "summary", details: true, account: "me", total: 2, counts: { mention: 1, system: 1 }, items: [item, sys, null] }
  const r = M.redactNotification(data)
  assert.equal(r.details, false)
  assert.equal(r.account, "me")
  jeq(r.counts, data.counts)
  jeq(r.items[0], { key: "notif:1", kind: "mention", group: "mention", url: item.url, updatedAt: 9, severity: "warn" })
  assert.equal(r.items[1], sys, "system notices keep their text")
  jeq(r.items[2], {})
  assert.ok(!JSON.stringify(r).includes("Secret") && !JSON.stringify(r).includes("mira"))
  assert.equal(data.items[0].title, "Secret plan", "the original is not changed")
  // already without details: returned as is
  const plain = { mode: "single", details: false, items: [item] }
  assert.equal(M.redactNotification(plain), plain)
  jeq(M.redactNotification(undefined), {})
  // and it words like a details-off card
  const c = M.notificationContent(M.redactNotification({ mode: "single", details: true, items: [item] }), tr)
  assert.equal(c.body, "Open Pingarchy to see it")
  assert.equal(c.key, "notif:1")
})

test("sparkPoints spans the box", () => {
  jeq([...M.sparkPoints([1], 100, 20)], [])
  const p = M.sparkPoints([0, 5, 10], 100, 20)
  assert.equal(p.length, 3)
  assert.equal(p[0].x, 0)
  assert.equal(p[2].x, 100)
  assert.ok(p[2].y < p[0].y)
  const flat = M.sparkPoints([3, 3], 100, 20)
  assert.equal(flat[0].y, 10)
})

test("parseThemeColor reads colors.toml", () => {
  const toml = 'accent = "#4fc3c7"\ngreen = "#7fb894"\ncolor2 = "#111111"\n# red = "#ff0000"\n'
  assert.equal(M.parseThemeColor(toml, "green").toLowerCase(), "#7fb894")
  assert.equal(M.parseThemeColor(toml, "red"), "")
  assert.equal(M.parseThemeColor(toml, "yellow"), "")
})

test("ciGlance counts live repos, worst first, honours CI mutes", () => {
  const repos = [
    { name: "o/a", ci: "passing", pushedAt: 3 },
    { name: "o/b", ci: "failing", pushedAt: 1 },
    { name: "o/c", ci: "running", pushedAt: 2 },
    { name: "o/d", ci: "failing", pushedAt: 5, archived: true },
    { name: "o/e", ci: "none" },
    { name: "o/f", ci: "failing", pushedAt: 9 },
    { name: "bad name", ci: "failing" },
  ]
  const g = M.ciGlance(repos, ["o/f"])
  jeq([g.failing, g.running, g.passing, g.none], [1, 1, 1, 2])
  jeq(g.watched.map(r => r.name), ["o/b", "o/c", "o/a"])
  jeq(M.ciGlance(null).watched, [])
})

test("topRepos ranks by stars and skips archived/zero", () => {
  const repos = [
    { name: "o/a", stars: 3, pushedAt: 1 },
    { name: "o/b", stars: 7 },
    { name: "o/c", stars: 3, pushedAt: 9 },
    { name: "o/d", stars: 50, archived: true },
    { name: "o/e", stars: 0 },
  ]
  jeq(M.topRepos(repos, 5).map(r => r.name), ["o/b", "o/c", "o/a"])
  jeq(M.topRepos(repos, 1).map(r => r.name), ["o/b"])
  assert.equal(M.repoShort("o/name"), "name")
})
