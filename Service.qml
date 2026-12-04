import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import "Model.js" as Model

// Owns the single backend process (backend/daemon.py) and mirrors its state
// as QML properties. Loaded once by the shell (service kind) and shared by
// every monitor's bar widget; Panel.qml falls back to an inline instance on
// bars that cannot hand services over. The backend starts only once a widget
// claims the service (`active`).
Item {
  id: root

  property var shell: null
  property var settings: ({})
  property bool active: false
  // Fed by the bar widget from its PluginBarApi.sessionLocked.
  property bool barSessionLocked: false

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // ------------------------------------------------------------ backend
  readonly property string backendPath: decodeURIComponent(String(Qt.resolvedUrl("backend/daemon.py")).replace(/^file:\/\//, ""))
  property bool backendRunning: false
  property bool backendReady: false
  property bool backendFailed: false
  property string backendError: ""
  property int crashCount: 0
  property real backendStartedAt: 0
  property int _seq: 0
  property var _pending: ({})
  // Write actions whose wait ran out: their answer is still applied when it
  // comes (an approval that went through is reported, not dropped).
  property var _late: ({})
  readonly property var _writeCmds: ["mark_read", "mark_all_read", "mute_thread", "rerun_failed", "approve_run"]
  // How long the panel waits for a write. The backend starts a queued write
  // within 20 s (Mark all read: 10 min) or answers "expired" unsent, and
  // answers at most 70 s after that, so its final answer always comes first
  // (docs/PROTOCOL.md).
  readonly property int writeWaitMs: 180000
  readonly property int markAllWaitMs: 900000

  // -------------------------------------------------------------- state
  property var snapshot: null
  readonly property bool snapshotLoaded: snapshot !== null
  readonly property var auth: snapshot && snapshot.auth ? snapshot.auth : ({ state: "checking", login: "", scopes: [], missing: [] })
  readonly property var sync: snapshot && snapshot.sync ? snapshot.sync : ({ state: "idle", lastSyncAt: 0, error: "" })
  readonly property var rate: snapshot && snapshot.rate ? snapshot.rate : ({ remaining: 0, limit: 0, resetAt: 0 })
  readonly property var quiet: snapshot && snapshot.quiet ? snapshot.quiet : ({ snoozedUntil: 0, quietHours: false, locked: false })
  readonly property var counts: snapshot && snapshot.counts ? snapshot.counts : ({ needsYou: 0, ci: 0, ciDefaultFailing: false, activityNew: 0 })
  readonly property var stats: snapshot && snapshot.stats ? snapshot.stats : ({})
  readonly property var sparks: snapshot && snapshot.sparks ? snapshot.sparks : ({})
  readonly property var repos: snapshot && Array.isArray(snapshot.repos) ? snapshot.repos : []
  readonly property string version: Model.VERSION
  // Newer release, from the backend's 6-hourly check: { version, url } or null.
  readonly property var update: snapshot && snapshot.update && Model.safeUrl(snapshot.update.url) !== ""
                                  && /^\d{1,4}\.\d{1,4}\.\d{1,4}$/.test(String(snapshot.update.version)) ? snapshot.update : null
  readonly property bool signedIn: auth.state === "ok"
  // Until the first request answers, auth reads "checking". A login and a
  // previous sync mean the cached data is still worth showing meanwhile.
  readonly property bool authPending: auth.state === "checking" && !(String(auth.login || "") !== "" && sync.lastSyncAt > 0)
  readonly property bool hasData: signedIn || (auth.state === "checking" && !authPending)

  // Optimistic hides: an item acted on disappears at once. Keys map to the
  // time they were hidden; see _hide() and _pruneHidden().
  property var _hidden: ({})
  function _visible(list) {
    if (!Array.isArray(list)) return []
    var hidden = _hidden
    if (Object.keys(hidden).length === 0) return list
    return list.filter(function(it) { return it && !hidden[it.key] })
  }
  readonly property var inbox: _visible(snapshot ? snapshot.inbox : [])
  readonly property var ci: _visible(snapshot ? snapshot.ci : [])
  readonly property var activity: _visible(snapshot ? snapshot.activity : [])

  // Ticks every 30 s so relative ages and snooze countdowns stay current.
  property real now: Date.now()
  Timer { interval: 30000; repeat: true; running: root.active; onTriggered: root.now = Date.now() }

  readonly property string iconState: Model.iconState(snapshot, { failed: backendFailed, now: now })
  readonly property int attention: Model.attentionCount(snapshot) - _hiddenAttention
  readonly property int _hiddenAttention: {
    var n = 0
    var hidden = _hidden
    var lists = [snapshot ? snapshot.inbox : [], snapshot ? snapshot.ci : []]
    for (var l = 0; l < lists.length; l++) {
      var list = Array.isArray(lists[l]) ? lists[l] : []
      for (var i = 0; i < list.length; i++) if (list[i] && hidden[list[i].key] && list[i].unread) n++
    }
    return Math.min(n, Model.attentionCount(snapshot))
  }
  readonly property bool snoozed: (quiet.snoozedUntil || 0) > now
  readonly property bool quietNow: quiet.quietHours === true

  readonly property string tooltipText: {
    var tick = now
    var title = "Pingarchy"
    switch (iconState) {
    case "error": return title + "\n" + strings.t("tooltip.backendFailed", "Backend stopped: open the panel to restart it")
    case "starting": return title + "\n" + strings.t("tooltip.starting", "Starting…")
    case "signin": return title + "\n" + strings.t("tooltip.signin", "Sign in to GitHub: open the panel")
    case "offline": return title + "\n" + strings.t("tooltip.offline", "Offline: showing the last known state")
    }
    var parts = []
    var n = counts.needsYou | 0
    var c = counts.ci | 0
    if (n > 0) parts.push(Model.fmt(strings.tn("tooltip.needsYou", n, "%1 need you"), n))
    if (c > 0) parts.push(Model.fmt(strings.tn("tooltip.ci", c, "%1 CI"), c))
    var line = parts.length ? parts.join(" · ") : strings.t("tooltip.clear", "Nothing needs you")
    var lines = [title, line]
    if (snoozed) lines.push(Model.fmt(strings.t("tooltip.snoozed", "Notifications snoozed until %1"), Qt.formatTime(new Date(quiet.snoozedUntil), Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)))
    else if (quietNow) lines.push(strings.t("tooltip.quiet", "Quiet hours"))
    if (sync.lastSyncAt > 0) {
      var age = Model.shortAge(sync.lastSyncAt, tick)
      lines.push(age === "now" ? strings.t("tooltip.syncedNow", "Synced just now") : Model.fmt(strings.t("tooltip.synced", "Synced %1 ago"), age))
    }
    return Model.sanitizeText(lines.join("\n"), 400).replace(/ {2,}/g, " ")
  }

  // Short transient messages for the panel's hint strip.
  property string toast: ""
  property string actionError: ""
  function showToast(text) { toast = Model.plain(text, 120); toastTimer.restart() }
  function _actionFailed(error) {
    var code = error && error.code
    if (code === "changed") actionError = strings.t("error.changed", "That has new activity since you saw it, so nothing was changed")
    else if (code === "expired") actionError = strings.t("error.expired", "That took too long to send, so nothing was changed")
    else if (code === "timeout") actionError = strings.t("error.noAnswerYet", "No answer from the backend yet. Pingarchy will tell you if it goes through.")
    else if (code === "account_changed") actionError = strings.t("error.accountChanged", "That was for a different GitHub account. Nothing was changed.")
    else actionError = Model.plain(error && error.message ? error.message : strings.t("error.generic", "Something went wrong"), 160)
    actionErrorTimer.restart()
  }
  Timer { id: toastTimer; interval: 2000; onTriggered: root.toast = "" }
  Timer { id: actionErrorTimer; interval: 8000; onTriggered: root.actionError = "" }

  function setting(name, fallback) {
    var value = settings ? settings[name] : undefined
    return value === undefined || value === null ? fallback : value
  }

  // ------------------------------------------------------------ requests

  function request(cmd, params, callback, timeoutMs) {
    if (!backend.running) {
      if (callback) callback(false, null, { code: "backend_down", message: strings.t("error.backendDown", "The backend is not running") })
      return ""
    }
    _seq += 1
    var id = "q" + _seq
    var next = Object.assign({}, _pending)
    next[id] = { cb: callback || null, deadline: Date.now() + (timeoutMs || 15000), write: _writeCmds.indexOf(cmd) !== -1 }
    _pending = next
    backend.write(JSON.stringify({ id: id, cmd: cmd, params: params || {} }) + "\n")
    return id
  }

  function _resolve(id, ok, data, error) {
    var entry = _pending[id]
    if (!entry) { _resolveLate(id, ok, data, error); return }
    var next = Object.assign({}, _pending)
    delete next[id]
    _pending = next
    if (entry.write && error && error.code === "timeout") {
      const late = Object.assign({}, _late)
      late[id] = { cb: entry.cb, until: Date.now() + 1800000 }
      _late = late
    }
    if (entry.cb) {
      try { entry.cb(ok, data, error) } catch (e) { console.warn("pingarchy: callback failed", e) }
    }
  }

  function _resolveLate(id, ok, data, error) {
    var entry = _late[id]
    if (!entry) return
    var next = Object.assign({}, _late)
    delete next[id]
    _late = next
    if (entry.cb) {
      try { entry.cb(ok, data, error) } catch (e) { console.warn("pingarchy: callback failed", e) }
    }
  }

  function _pruneLate() {
    var t = Date.now(), next = {}, n = 0
    for (const id of Object.keys(_late)) if (_late[id].until > t) { next[id] = _late[id]; n++ }
    if (n !== Object.keys(_late).length) _late = next
  }

  function _failAllPending(message) {
    _late = ({})  // that backend is gone: no answer will come
    var ids = Object.keys(_pending)
    for (var i = 0; i < ids.length; i++) _resolve(ids[i], false, null, { code: "backend_down", message: message })
  }

  Timer {
    interval: 1000
    repeat: true
    running: Object.keys(root._pending).length > 0 || Object.keys(root._late).length > 0
    onTriggered: {
      root._pruneLate()
      var t = Date.now()
      var ids = Object.keys(root._pending)
      for (var i = 0; i < ids.length; i++) {
        var entry = root._pending[ids[i]]
        if (entry && entry.deadline < t)
          root._resolve(ids[i], false, null, { code: "timeout", message: strings.t("error.timeout", "The backend did not answer in time") })
      }
    }
  }

  // -------------------------------------------------------------- events

  function _handleLine(line) {
    if (!line || line.length === 0 || line.length > 4 * 1024 * 1024) return
    var msg
    try { msg = JSON.parse(line) } catch (e) { console.warn("pingarchy: bad backend line"); return }
    if (!msg || typeof msg !== "object") return
    var type = String(msg.type || "")
    if (type === "reply") _resolve(String(msg.id || ""), msg.ok === true, msg.data, msg.error || null)
    else if (type === "snapshot") _applySnapshot(msg.data)
    else if (type === "notify") _queueNotification(msg.data)
    else if (type === "log" && msg.data) console.info("pingarchy:", Model.plain(msg.data.message, 300))
  }

  function _applySnapshot(s) {
    if (!s || typeof s !== "object") return
    snapshot = s
    _pruneHidden()
    crashCount = 0
  }

  function _hello() {
    request("hello", { protocol: 1 }, function(ok, data, error) {
      if (!ok) {
        backendFailed = true
        backendError = Model.plain(error && error.message ? error.message : "hello failed", 200)
        backend.running = false
        return
      }
      backendReady = true
      // The backend handles requests in order and starts polling on
      // set_config, so send the lock state first.
      request("set_locked", { locked: locked })
      if (_panelOpen) request("set_panel_open", { open: true })
      _lastConfigJson = ""
      _pushConfig()
    }, 10000)
  }

  // ---------------------------------------------------------------- config

  property string _lastConfigJson: ""
  property var _ackedConfig: null  // the config the backend last confirmed
  function _pushConfig() {
    if (!backendReady) return
    var cfg = Model.buildConfig(settings)
    var json = JSON.stringify(cfg)
    if (json === _lastConfigJson) return
    _lastConfigJson = json
    request("set_config", { config: cfg }, function(ok) { if (ok) root._ackedConfig = cfg })
  }
  // Desktop notifications and their details take effect at once, not after
  // the debounce: the backend handles commands in order, so every card sent
  // after this is checked against the new setting, and turning details off
  // withdraws the cards already showing before it replies. Until it does,
  // the settings show the change as still applying.
  readonly property bool notifySettingsPending: {
    var want = Model.buildConfig(settings)
    var have = _ackedConfig
    return backendReady && !!have && (want.desktopNotifications !== have.desktopNotifications
                                      || want.notificationDetails !== have.notificationDetails)
  }
  onSettingsChanged: {
    _applyNotifySettings()
    var want = Model.buildConfig(settings)
    var last = _lastConfigJson ? JSON.parse(_lastConfigJson) : null
    if (last && (want.desktopNotifications !== last.desktopNotifications
                 || want.notificationDetails !== last.notificationDetails)) {
      configTimer.stop()
      _pushConfig()
    } else {
      configTimer.restart()
    }
  }
  Timer { id: configTimer; interval: 300; onTriggered: root._pushConfig() }

  // ------------------------------------------------------------ lock state
  // The lock service is off limits to third-party plugins. Omarchy 4.6+
  // exposes sessionLocked on PluginBarApi (Panel.qml passes it in here) and
  // on PluginShellApi for full-bar plugins. Omarchy 4.5.0 has no lock signal
  // for plugins, so there this stays false and polling simply continues.
  readonly property bool locked: barSessionLocked || !!(shell && shell.sessionLocked === true)
  onLockedChanged: if (backendReady) request("set_locked", { locked: locked })

  property bool _panelOpen: false
  function setPanelOpen(open) {
    if (_panelOpen === open) return
    _panelOpen = open
    if (backendReady) request("set_panel_open", { open: open })
    if (open) now = Date.now()
  }

  // --------------------------------------------------------------- actions

  // Optimistic hides outlive the snapshot that may still carry the item
  // (the backend replies before its next sync), then expire on their own.
  function _hide(key) {
    var next = Object.assign({}, _hidden)
    next[key] = Date.now()
    _hidden = next
  }
  function _pruneHidden() {
    var keys = Object.keys(_hidden)
    if (keys.length === 0) return
    var cutoff = Date.now() - 20000
    var next = {}
    for (var i = 0; i < keys.length; i++) if (_hidden[keys[i]] > cutoff) next[keys[i]] = _hidden[keys[i]]
    _hidden = next
  }
  function _unhide(key) {
    if (!_hidden[key]) return
    var next = Object.assign({}, _hidden)
    delete next[key]
    _hidden = next
  }

  function refresh(force) {
    request("refresh", { force: force === true }, function(ok, data, error) {
      if (!ok && force) _actionFailed(error)
    }, 60000)
  }

  function findItem(key) {
    var lists = [snapshot ? snapshot.inbox : [], snapshot ? snapshot.ci : [], snapshot ? snapshot.activity : []]
    for (var l = 0; l < lists.length; l++) {
      var list = Array.isArray(lists[l]) ? lists[l] : []
      for (var i = 0; i < list.length; i++) if (list[i] && list[i].key === key) return list[i]
    }
    return null
  }

  function openUrl(url) {
    var safe = Model.safeUrl(url)
    if (safe === "") { _actionFailed({ message: strings.t("error.badLink", "That link is not a GitHub page") }); return false }
    Qt.openUrlExternally(safe)
    return true
  }

  // Open an item on GitHub; reading it there counts as read here too.
  // `seen` is the version the user saw (see markRead).
  function openItem(item, account, seen) {
    if (!item) return
    if (!openUrl(item.url)) return
    if (item.threadId > 0 && item.unread && sameAccount(_accountFor(account))) markRead(item, true, account, seen)
  }

  // A thread is marked read only as the user saw it: `seen` is its
  // updatedAt then (default: as shown now). If it has changed since, the
  // backend leaves it unread (code "changed") instead of marking the new
  // activity read unseen.
  function _seenOf(item, seen) {
    return seen === undefined ? (Number(item.updatedAt) || 0) : (Number(seen) || 0)
  }

  // ------------------------------------------------- GitHub write actions
  // Every write action names the GitHub account it was made for: the login
  // signed in when the user started it (opened its confirmation, clicked the
  // card), or the login a desktop notification was about. The backend
  // refuses it, before changing anything, unless that is still the verified
  // account; it is checked here first so nothing is hidden optimistically.
  readonly property string accountLogin: String(auth.login || "")

  function sameAccount(account) {
    var a = String(account === undefined || account === null ? "" : account).toLowerCase()
    return a !== "" && a === accountLogin.toLowerCase()
  }

  function _accountFor(account) {
    return account === undefined ? accountLogin : String(account || "")
  }

  function _wrongAccount() {
    if (accountLogin === "") _actionFailed({ code: "signed_out", message: strings.t("error.signInFirst", "Sign in to GitHub first. Nothing was changed.") })
    else _actionFailed({ code: "account_changed", message: strings.t("error.accountChanged", "That was for a different GitHub account. Nothing was changed.") })
  }

  function markRead(item, quietly, account, seen) {
    if (!item || !item.key) return
    var acct = _accountFor(account)
    if (!sameAccount(acct)) { _wrongAccount(); return }
    _hide(item.key)
    request("mark_read", { key: item.key, seen: _seenOf(item, seen), account: acct }, function(ok, data, error) {
      if (!ok) { _unhide(item.key); _actionFailed(error) }
      else if (!quietly) showToast(strings.t("toast.markedRead", "Marked as read"))
    }, writeWaitMs)
  }

  // The unread notification threads on screen, as the user sees them now:
  // what "Mark all read" counts in its confirmation and then marks.
  function unreadThreads() {
    var out = []
    for (var i = 0; i < inbox.length && out.length < 200; i++) {
      const it = inbox[i]
      if (it && it.threadId > 0 && it.unread) out.push({ key: it.key, seen: Number(it.updatedAt) || 0 })
    }
    return out
  }

  // Marks exactly `threads` (from unreadThreads() when the confirmation
  // opened), never the whole GitHub inbox: nothing filtered out, hidden, or
  // newer than what was confirmed. Threads that changed since stay unread.
  function markAllRead(account, threads) {
    var acct = _accountFor(account)
    if (!sameAccount(acct)) { _wrongAccount(); return }
    var items = Array.isArray(threads) ? threads.slice(0, 200) : []
    if (items.length === 0) return
    var keys = items.map(function(t) { return t.key })
    var stamp = Date.now()
    var next = Object.assign({}, _hidden)
    for (const k of keys) next[k] = stamp
    _hidden = next
    request("mark_all_read", { items: items, account: acct }, function(ok, data, error) {
      if (!ok) { for (const k of keys) _unhide(k); _actionFailed(error); return }
      var skippedKeys = data && Array.isArray(data.skippedKeys) ? data.skippedKeys : []
      for (const k of skippedKeys) _unhide(k)  // left unread: show them again now
      var skipped = data ? (data.skipped | 0) : 0
      var expired = data ? (data.expired | 0) : 0
      if (skipped > 0 || expired > 0) refresh(true)
      if (expired > 0)
        showToast(Model.fmt(strings.tn("toast.someExpired", expired, "Took too long: %1 stayed unread"), expired))
      else if (skipped > 0)
        showToast(Model.fmt(strings.tn("toast.someChanged", skipped, "%1 had new activity and stayed unread"), skipped))
      else showToast(strings.t("toast.allRead", "All caught up"))
    }, markAllWaitMs)  // up to 200 threads, one after another
  }

  function muteThread(item, account) {
    if (!item || !(item.threadId > 0)) return
    var acct = _accountFor(account)
    if (!sameAccount(acct)) { _wrongAccount(); return }
    _hide(item.key)
    request("mute_thread", { key: item.key, seen: _seenOf(item), account: acct }, function(ok, data, error) {
      if (!ok) { _unhide(item.key); _actionFailed(error) }
      else if (data && data.markedRead === false) {
        // muted, but it had new activity by then: left unread, shown again
        _unhide(item.key)
        refresh(true)
        showToast(strings.t("toast.mutedUnread", "Muted on GitHub. It had new activity, so it stayed unread"))
      } else showToast(strings.t("toast.threadMuted", "Muted on GitHub and marked read"))
    }, writeWaitMs)
  }

  function snooze(item, minutes, account) {
    if (!item || !item.key) return
    var acct = _accountFor(account)
    if (!sameAccount(acct)) { _wrongAccount(); return }
    _hide(item.key)
    request("snooze", { key: item.key, minutes: minutes, account: acct }, function(ok, data, error) {
      if (!ok) { _unhide(item.key); _actionFailed(error) }
      else showToast(strings.t("toast.snoozed", "Snoozed"))
    }, 15000)
  }

  function dismiss(item, account) {
    if (!item || !item.key) return
    var acct = _accountFor(account)
    if (!sameAccount(acct)) { _wrongAccount(); return }
    _hide(item.key)
    request("dismiss", { key: item.key, account: acct }, function(ok, data, error) {
      if (!ok) { _unhide(item.key); _actionFailed(error) }
    }, 15000)
  }

  function snoozeAll(minutes) {
    request("snooze_all", { minutes: minutes }, function(ok, data, error) {
      if (!ok) _actionFailed(error)
      else showToast(minutes > 0 ? strings.t("toast.snoozedAll", "Notifications snoozed") : strings.t("toast.unsnoozed", "Notifications back on"))
    }, 15000)
  }

  function rerun(item, account) {
    if (!item || !(item.runId > 0) || !Model.validRepo(item.repo)) return
    var acct = _accountFor(account)
    if (!sameAccount(acct)) { _wrongAccount(); return }
    request("rerun_failed", { repo: item.repo, runId: item.runId, seen: _seenOf(item), account: acct }, function(ok, data, error) {
      if (!ok) _actionFailed(error)
      else showToast(strings.t("toast.rerun", "Re-running failed jobs"))
    }, writeWaitMs)
  }

  function approve(item, account) {
    if (!item || !(item.runId > 0) || !Model.validRepo(item.repo)) return
    var acct = _accountFor(account)
    if (!sameAccount(acct)) { _wrongAccount(); return }
    request("approve_run", { repo: item.repo, runId: item.runId, seen: _seenOf(item), account: acct }, function(ok, data, error) {
      if (!ok) _actionFailed(error)
      else { _hide(item.key); showToast(strings.t("toast.approved", "Workflow run approved")) }
    }, writeWaitMs)
  }

  function diagnostics(callback) { request("diagnostics", {}, callback, 15000) }

  // Opens the release page. Pingarchy does not update itself: the page has
  // the notes, and `omarchy plugin update` shows the diff and asks first.
  function runUpdate() {
    openUrl(update && update.url ? update.url : Model.REPO_URL + "/releases")
  }

  // Opens a terminal for `gh auth login` (interactive, needs a browser).
  function signIn() {
    Quickshell.execDetached(["omarchy-launch-floating-terminal-with-presentation",
                             "gh auth login --web --hostname github.com --git-protocol https"])
    signInRecheck.restart()
  }
  // After a sign-in attempt, ask for a sync every 5 s for 2 minutes.
  property int _signInChecks: 0
  Timer {
    id: signInRecheck
    interval: 5000
    repeat: true
    onRunningChanged: if (running) root._signInChecks = 0
    onTriggered: {
      if (root.signedIn || ++root._signInChecks > 24) { stop(); return }
      root.refresh(true)
    }
  }

  function openSponsor() { Qt.openUrlExternally(Model.SPONSOR_URL) }
  function openRepo() { Qt.openUrlExternally(Model.REPO_URL) }

  // --------------------------------------------------------- notifications
  // The backend decided an event deserves a pop-up; we word it in the
  // user's language and hand it back to the backend, which sends it to the
  // notification service over the session bus (backend/notifier.py). The
  // text never goes on a command line, where other local users could read
  // it. One at a time, so a summary's id can be captured and replaced.

  property var _notifyQueue: []
  property bool _notifyBusy: false
  property string _summaryId: ""
  property string _summaryAccount: ""  // whose summary _summaryId shows
  // The card's buttons run `omarchy-shell pl0xuee.pingarchy <method> <token>`,
  // and that command line is public. So they carry a random token, never the
  // item key (which names the repository); this maps the token back.
  // Each token also keeps the account the notification was about (the
  // backend tags every notification with it). The buttons send that login
  // with their action, so after a switch to another GitHub account an old
  // card, or one still queued here, can never act on the new account.
  property var _notifyTokens: ({})
  // A switch drops what is still queued for the previous account (one about
  // no account, like "signed out", stays) and every old card's buttons.
  onAccountLoginChanged: {
    var login = accountLogin.toLowerCase()
    // keep the new account's own tokens: its notifications can arrive just
    // before the snapshot that changes the login
    var kept = ({})
    for (const t in _notifyTokens) if (_notifyTokens[t].login === login) kept[t] = _notifyTokens[t]
    _notifyTokens = kept
    if (_summaryAccount !== login) _summaryId = ""
    _notifyQueue = _notifyQueue.filter(function(d) {
      var a = String(d.account || "").toLowerCase()
      return a === "" || a === login
    })
  }

  // Settings apply to what is still queued, not only to new events: off
  // drops the queue, and turning details off strips them from every queued
  // event. The backend checks again at display (Engine.desktop_refusal).
  function _applyNotifySettings() {
    if (setting("desktopNotifications", true) === false) _notifyQueue = []
    else if (setting("notificationDetails", false) !== true) _notifyQueue = _notifyQueue.map(Model.redactNotification)
  }

  function _queueNotification(data) {
    if (!data || typeof data !== "object") return
    if (setting("desktopNotifications", true) === false) return
    var q = _notifyQueue.slice()
    q.push(data)
    if (q.length > 10) q = q.slice(q.length - 10)
    _notifyQueue = q
    _drainNotifications()
  }

  function _newToken(key, url, account, seen) {
    var token = ""
    for (var i = 0; i < 4; i++) token += Math.floor(Math.random() * 0x100000000).toString(16).padStart(8, "0")
    var tokens = Object.assign({}, _notifyTokens)
    tokens[token] = { key: key, url: url, login: String(account || "").toLowerCase(), seen: Number(seen) || 0 }
    var all = Object.keys(tokens)
    if (all.length > 200) delete tokens[all[0]]
    _notifyTokens = tokens
    return token
  }

  function _drainNotifications() {
    if (_notifyBusy || _notifyQueue.length === 0 || !backendReady) return
    var q = _notifyQueue.slice()
    var data = q.shift()
    _notifyQueue = q
    // details only while the setting is still on, whatever the event says
    if (setting("notificationDetails", false) !== true) data = Model.redactNotification(data)
    // The account the notification is about, from the backend. Its buttons
    // act only for that account; "" (e.g. signed out) gives inert buttons.
    var account = String(data.account || "")
    var c = Model.notificationContent(data, strings)
    if (!c.headline) { _drainNotifications(); return }
    var summary = data.mode !== "single"
    // `account` too: the backend shows it only if that is still the
    // verified account, so one already on its way when the account changes
    // is dropped there, and the change closes the previous account's cards.
    // `key`: the item a single card is about, over the private pipe only,
    // so the backend can check at display that it is still wanted (not
    // muted, filtered, hidden or set to a level without pop-ups since)
    var params = { headline: c.headline, body: c.body, urgency: c.urgency, glyph: Model.GLYPH, account: account,
                   details: data.details === true,
                   key: summary ? "" : String(c.key || "").substring(0, 200) }
    if (summary && /^[0-9]{1,10}$/.test(_summaryId)) params.replacesId = Number(_summaryId)
    var key = String(c.key || "")
    if (!summary && /^[a-z_]{1,20}:[A-Za-z0-9:_.\/-]{1,180}$/.test(key)) {
      // the version the card shows: its buttons mark that, not newer activity
      const shown = Array.isArray(data.items) && data.items[0] ? data.items[0].updatedAt : 0
      var token = _newToken(key, c.url, account, shown)
      params.actions = [
        { label: /^notif:/.test(key) ? strings.t("notify.openRead", "Open and mark read") : strings.t("notify.open", "Open"), argv: ["omarchy-shell", Model.PLUGIN_ID, "openItem", token] },
        { label: strings.t("notify.markRead", "Mark read"), argv: ["omarchy-shell", Model.PLUGIN_ID, "markRead", token] }
      ]
    } else {
      // A summary lists a few examples of more events, so it has no button
      // that marks anything: Mark all read is in the panel, which shows and
      // counts exactly what it marks and asks first.
      params.actions = [
        { label: strings.t("notify.openPanel", "Open panel"), argv: ["omarchy-shell", "shell", "summon", Model.PLUGIN_ID] }
      ]
    }
    _notifyBusy = true
    request("notify", params, function(ok, result, error) {
      if (ok && summary && result && /^[0-9]{1,10}$/.test(String(result.id))) {
        _summaryId = String(result.id)
        _summaryAccount = account.toLowerCase()
      }
      var code = !ok && error ? error.code : ""
      // details were turned off before the backend showed it: word it again
      // without them, first in line
      if (code === "details_off" && data.details === true)
        root._notifyQueue = [Model.redactNotification(data)].concat(root._notifyQueue)
      // account_changed: about the previous account; suppressed: turned off,
      // snoozed or quiet hours since. Both dropped on purpose.
      else if (!ok && code !== "account_changed" && code !== "suppressed")
        console.warn("pingarchy: notification not shown:", Model.plain(error && error.message ? error.message : "", 200))
      _notifyBusy = false
      Qt.callLater(root._drainNotifications)
    }, 10000)
  }
  onBackendReadyChanged: if (backendReady) Qt.callLater(root._drainNotifications)

  function _tokenValid(tok) {
    return !!tok && sameAccount(tok.login)
  }

  // --------------------------------------------------------------- IPC
  // One target for the whole shell (the service exists once), so it works
  // the same with one bar or five. Opening the panel goes through the
  // shell's own summon routing, which picks the right monitor.
  Commons.ShellIpc {
    target: Model.PLUGIN_ID
    enabled: root.active

    // `ref` is a notification token. A token keeps the account its card was
    // about, and only a token for the signed-in account may change anything
    // (mark read, dismiss). Anything else (a raw item key from a card sent
    // by Pingarchy 0.1.0-0.1.2, a token from before a restart or for another
    // account) can only open a page: it never writes, locally or on GitHub.
    function openItem(ref: string): string {
      var r = String(ref || "")
      var tok = root._notifyTokens[r]
      if (!root._tokenValid(tok)) {
        // inert: open the page (the item's, if this was its key or token)
        const known = tok ? null : root.findItem(r)
        const url = tok && tok.url ? tok.url : (known ? known.url : "")
        if (url === "" || !root.openUrl(url)) Qt.openUrlExternally(Model.NOTIFICATIONS_URL)
        return "gone"
      }
      var k = tok.key
      var item = root.findItem(k)
      if (item) { root.openItem(item, tok.login, tok.seen); return "ok" }
      if (tok.url && root.openUrl(tok.url)) {
        if (!/^notif:/.test(k)) root.request("dismiss", { key: k, account: tok.login })
        else root.request("mark_read", { key: k, seen: tok.seen, account: tok.login })
        return "ok"
      }
      Qt.openUrlExternally(Model.NOTIFICATIONS_URL)
      return "gone"
    }
    function markRead(ref: string): string {
      var tok = root._notifyTokens[String(ref || "")]
      if (!root._tokenValid(tok)) return "gone"
      var k = tok.key
      if (k.length === 0 || k.length > 200) return "bad key"
      var item = root.findItem(k)
      if (item && !(item.threadId > 0)) { root.dismiss(item, tok.login); return "ok" }
      if (!item && !/^notif:/.test(k)) { root.request("dismiss", { key: k, account: tok.login }); return "ok" }
      if (item) root.markRead(item, true, tok.login, tok.seen)
      else root.request("mark_read", { key: k, seen: tok.seen, account: tok.login })
      return "ok"
    }
    // The "Mark all read" buttons on summary cards sent by earlier
    // versions: `markAllRead` (0.1.0-0.1.3, no account) and
    // `markSummaryRead <token>` (0.1.4-0.1.6). A summary shows only a few
    // examples, so neither marks anything any more: they open the panel,
    // where Mark all read counts exactly what it marks and asks first.
    function markAllRead(): string {
      Quickshell.execDetached(["omarchy-shell", "shell", "summon", Model.PLUGIN_ID])
      return "gone"
    }
    function markSummaryRead(ref: string): string {
      Quickshell.execDetached(["omarchy-shell", "shell", "summon", Model.PLUGIN_ID])
      return "gone"
    }
    function refresh(): string { root.refresh(true); return "ok" }
    function snoozeAll(minutes: int): string {
      var m = Math.max(0, Math.min(10080, Number(minutes) | 0))
      root.snoozeAll(m)
      return "ok"
    }
    function status(): string {
      return JSON.stringify({
        state: root.iconState,
        needsYou: root.counts.needsYou | 0,
        ci: root.counts.ci | 0,
        ciDefaultFailing: root.counts.ciDefaultFailing === true,
        snoozedUntil: root.quiet.snoozedUntil || 0,
        lastSyncAt: root.sync.lastSyncAt || 0,
        login: Model.plain(root.auth.login, 39)
      })
    }
    function toggle(): void { Quickshell.execDetached(["omarchy-shell", "shell", "toggle", Model.PLUGIN_ID]) }
    function open(): void { Quickshell.execDetached(["omarchy-shell", "shell", "summon", Model.PLUGIN_ID]) }
    function close(): void { Quickshell.execDetached(["omarchy-shell", "shell", "hide", Model.PLUGIN_ID]) }
  }

  // --------------------------------------------------------------- process

  function restartBackend() {
    crashCount = 0
    backendFailed = false
    backendError = ""
    restartTimer.stop()
    if (backend.running) backend.running = false
    else _startBackend()
  }

  function _startBackend() {
    if (!active || backend.running) return
    backendReady = false
    backendStartedAt = Date.now()
    backend.running = true
  }

  onActiveChanged: {
    if (active) _startBackend()
    else if (backend.running) backend.running = false
  }
  Component.onCompleted: if (active) _startBackend()
  Component.onDestruction: {
    restartTimer.stop()
    backend.running = false
  }

  Process {
    id: backend
    command: ["python3", "-I", "-u", root.backendPath]
    stdinEnabled: true
    running: false

    stdout: SplitParser {
      onRead: function(line) { root._handleLine(line) }
    }
    stderr: SplitParser {
      onRead: function(line) { console.warn("pingarchy backend:", Model.sanitizeText(line, 400)) }
    }

    onRunningChanged: {
      root.backendRunning = running
      if (running) { root._hello(); return }
      root.backendReady = false
      root._failAllPending(strings.t("error.backendDown", "The backend is not running"))
      if (!root.active || root.backendFailed) return
      var lived = Date.now() - root.backendStartedAt
      root.crashCount = lived > 300000 ? 1 : root.crashCount + 1
      if (root.crashCount > 5) {
        root.backendFailed = true
        root.backendError = strings.t("error.backendCrashed", "The backend keeps stopping. Restart it from the panel, or check ~/.local/state/pingarchy/daemon.log.")
        return
      }
      restartTimer.interval = Math.min(60000, 1000 * Math.pow(2, Math.max(0, root.crashCount - 1)))
      restartTimer.restart()
    }
  }

  Timer {
    id: restartTimer
    repeat: false
    onTriggered: root._startBackend()
  }
}
