import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// Every Pingarchy setting, data-driven: one row list, one cursor.
// j/k move, h/l change the value in place, Enter toggles or activates.
Item {
  id: root

  property var svc: null
  property var tr: null
  property var theme: null
  property bool shown: false
  property real maxHeight: Style.space(420)
  property var widgetSettings: ({})

  signal widgetSettingChanged(string key, var value)
  signal confirmRequested(string message, string confirmText, var action)

  function t(key, fallback) { return tr ? tr.t(key, fallback) : fallback }
  function setting(name, fallback) {
    var s = widgetSettings || {}
    return s[name] === undefined || s[name] === null ? fallback : s[name]
  }

  readonly property var kindLabels: ({
    review_requested: "Review requested", mention: "Mentions", assign: "Assigned to you",
    issue_opened: "New issues", pr_opened: "New pull requests", comment: "Comments on your repos",
    changes_requested: "Changes requested on your PRs", merge_conflict: "Merge conflicts", pr_approved: "Your PR approved",
    ci_failed_default: "Default branch failing", ci_failed_pr: "Your PR checks failing", ci_recovered: "CI recovered",
    workflow_approval: "Fork run awaiting approval", deployment_approval: "Deployment awaiting review",
    security_alert: "Security alerts",
    star: "Stars", milestone: "Star milestones", fork: "Forks", follower: "New followers",
    sponsor_new: "New sponsors", sponsor_cancel: "Sponsor cancellations", sponsor_tier: "Sponsor tier changes",
    release: "Releases you watch", discussion: "Discussions"
  })
  readonly property var groupLabels: ({
    needsYou: "Needs you", ci: "CI", security: "Security", activity: "Activity"
  })

  readonly property var levelOptions: [
    { value: "notify", label: t("level.notify", "Notify"), tooltip: t("level.notifyTip", "Pop-up and count") },
    { value: "badge", label: t("level.badge", "Badge"), tooltip: t("level.badgeTip", "Count only, no pop-up") },
    { value: "off", label: t("level.off", "Off"), tooltip: t("level.offTip", "Hidden") }
  ]

  readonly property int mutedCount: (Array.isArray(setting("mutedRepos", [])) ? setting("mutedRepos", []).length : 0)
                                  + (Array.isArray(setting("mutedCiRepos", [])) ? setting("mutedCiRepos", []).length : 0)

  // Row descriptors. type: header | toggle | levels | choice | time | action
  readonly property var rows: {
    var r = []
    var quiet = setting("quietHoursEnabled", false) === true
    // not shown as in effect until the backend confirmed it (Service.qml)
    var applying = !!(svc && svc.notifySettingsPending)
    r.push({ type: "header", label: t("settings.notifications", "Notifications") })
    r.push({ type: "toggle", key: "desktopNotifications", value: setting("desktopNotifications", true) !== false,
             title: t("settings.desktop", "Desktop notifications"),
             subtitle: applying ? t("settings.applying", "Applying…") : t("settings.desktopHelp", "Pop-ups for anything set to Notify") })
    r.push({ type: "toggle", key: "notificationDetails", value: setting("notificationDetails", false) === true,
             title: t("settings.details", "Show details in notifications"),
             subtitle: applying ? t("settings.applying", "Applying…") : t("settings.detailsHelp", "Repository, title and person on pop-ups") })
    r.push({ type: "toggle", key: "showBadgeCount", value: setting("showBadgeCount", true) !== false,
             title: t("settings.badge", "Count on the bar icon") })
    r.push({ type: "toggle", key: "hideWhenIdle", value: setting("hideWhenIdle", false) === true,
             title: t("settings.dimIdle", "Dim the icon when all clear") })

    r.push({ type: "header", label: t("settings.quiet", "Quiet hours") })
    r.push({ type: "toggle", key: "quietHoursEnabled", value: quiet,
             title: t("settings.quietEnabled", "Quiet hours"),
             subtitle: t("settings.quietHelp", "Hold pop-ups, then show one summary when they end") })
    if (quiet) {
      r.push({ type: "time", key: "quietHoursStart", value: Model.stepTime(setting("quietHoursStart", "22:00"), 0),
               title: t("settings.quietStart", "From") })
      r.push({ type: "time", key: "quietHoursEnd", value: Model.stepTime(setting("quietHoursEnd", "08:00"), 0),
               title: t("settings.quietEnd", "Until") })
      r.push({ type: "toggle", key: "quietHoursAllowUrgent", value: setting("quietHoursAllowUrgent", false) === true,
               title: t("settings.allowUrgent", "Let urgent alerts through"),
               subtitle: t("settings.allowUrgentHelp", "Failing default branch and security alerts") })
    }

    var levels = setting("levels", {})
    for (var g = 0; g < Model.SETTING_GROUPS.length; g++) {
      var grp = Model.SETTING_GROUPS[g]
      r.push({ type: "header", label: t("settings.group." + grp.key, root.groupLabels[grp.key] || grp.key) })
      for (var k = 0; k < grp.kinds.length; k++) {
        var kind = grp.kinds[k]
        r.push({ type: "levels", key: kind, value: Model.levelFor(levels, kind),
                 title: t("kind." + kind, root.kindLabels[kind] || kind) })
      }
      if (grp.key === "activity") {
        r.push({ type: "choice", key: "starMode", value: String(setting("starMode", "digest")),
                 title: t("settings.starMode", "Star pop-ups"),
                 options: [
                   { value: "each", label: t("starMode.each", "Each") },
                   { value: "digest", label: t("starMode.digest", "Daily") },
                   { value: "milestones", label: t("starMode.milestones", "Milestones") },
                   { value: "off", label: t("starMode.off", "Off") }
                 ] })
      }
    }

    r.push({ type: "header", label: t("settings.filters", "Filters") })
    r.push({ type: "toggle", key: "ignoreBots", value: setting("ignoreBots", true) !== false,
             title: t("settings.ignoreBots", "Ignore bots"),
             subtitle: t("settings.ignoreBotsHelp", "Dependabot, Renovate and GitHub Actions") })
    r.push({ type: "toggle", key: "ignoreDrafts", value: setting("ignoreDrafts", false) === true,
             title: t("settings.ignoreDrafts", "Ignore draft pull requests") })
    r.push({ type: "choice", key: "pollIntervalSec", value: String(setting("pollIntervalSec", 60)),
             title: t("settings.poll", "Check every"),
             options: [
               { value: "60", label: t("poll.1m", "1m") },
               { value: "300", label: t("poll.5m", "5m") },
               { value: "900", label: t("poll.15m", "15m") }
             ] })
    if (mutedCount > 0)
      r.push({ type: "action", key: "unmuteAll",
               title: Model.fmt(t("settings.unmuteAll", "Unmute all repos (%1)"), mutedCount),
               subtitle: t("settings.unmuteAllHelp", "Mute a repo from any row with M") })

    r.push({ type: "header", label: t("settings.about", "About") })
    var upd = svc ? svc.update : null
    r.push({ type: "action", key: "version", chevron: true,
             title: upd ? Model.fmt(t("settings.updateTo", "Update to %1"), upd.version)
                        : Model.fmt(t("settings.version", "Pingarchy %1"), svc ? svc.version : ""),
             subtitle: upd ? Model.fmt(t("settings.updateHelp", "You have %1 · Enter to open the release notes"), svc.version)
                           : t("settings.upToDate", "Up to date · Enter for release notes") })
    if (svc && svc.hasData)
      r.push({ type: "action", key: "account",
               title: Model.fmt(t("settings.signedInAs", "Signed in as %1"), Model.plain(svc.auth.login, 39)),
               subtitle: t("settings.accountHelp", "Uses your GitHub CLI login · Enter to switch") })
    r.push({ type: "toggle", key: "showSponsorLink", value: setting("showSponsorLink", true) !== false,
             title: t("settings.sponsorLink", "Show the Sponsor link") })
    r.push({ type: "action", key: "star", title: t("settings.star", "Star Pingarchy on GitHub"), chevron: true })
    r.push({ type: "action", key: "sponsor", title: t("settings.sponsor", "Sponsor the developer"), chevron: true,
             subtitle: "github.com/sponsors/pl0xuee" })
    return r
  }

  readonly property var selectable: {
    var out = []
    for (var i = 0; i < rows.length; i++) if (rows[i].type !== "header") out.push(i)
    return out
  }

  property int cursorRow: -1          // index into rows, -1 = no cursor
  readonly property bool editing: false
  readonly property var currentRow: cursorRow >= 0 && cursorRow < rows.length ? rows[cursorRow] : null
  readonly property string hint: {
    var r = currentRow
    if (!r) return ""
    switch (r.type) {
    case "toggle": return t("hint.toggle", "⏎ toggle")
    case "levels": case "choice": return t("hint.choice", "h/l change")
    case "time": return t("hint.time", "h/l −/+ 30 min")
    default: return t("hint.activate", "⏎ open")
    }
  }

  // Rows appear/disappear (quiet hours, unmute): keep the cursor on its key.
  property string _cursorKey: ""
  onRowsChanged: {
    if (cursorRow < 0) return
    for (var i = 0; i < rows.length; i++) if (rows[i].key === _cursorKey && rows[i].type !== "header") { cursorRow = i; return }
    cursorRow = selectable.length ? selectable[Math.min(selectable.length - 1, Math.max(0, selectable.indexOf(cursorRow)))] : -1
  }

  function setCursor(i) {
    cursorRow = i
    _cursorKey = i >= 0 && i < rows.length ? rows[i].key : ""
  }

  function reset() {
    setCursor(-1)
    pointerGate.reset()
    flick.contentY = 0
  }

  function moveCursor(dx, dy) {
    pointerGate.reset()
    if (dy !== 0) {
      if (cursorRow < 0) {
        if (dy < 0 || selectable.length === 0) return false
        setCursor(selectable[0])
        _reveal()
        return true
      }
      var pos = selectable.indexOf(cursorRow) + dy
      if (pos < 0) { setCursor(-1); return false }
      setCursor(selectable[Math.min(selectable.length - 1, pos)])
      _reveal()
      return true
    }
    if (dx !== 0 && currentRow) { step(currentRow, dx); return true }
    return dx === 0
  }

  function activate() {
    var r = currentRow
    if (!r) return
    if (r.type === "time") step(r, 1)
    else if (r.type === "levels" || r.type === "choice") step(r, 1, true)
    else run(r)
  }

  function back() { return false }
  function textKey(text) { return false }

  function _options(r) {
    if (r.type === "levels") return Model.LEVELS
    return (r.options || []).map(function(o) { return o.value })
  }

  function step(r, dir, wrap) {
    if (r.type === "toggle") { if ((dir > 0) !== r.value) run(r); return }
    if (r.type === "time") { setValue(r, Model.stepTime(r.value, dir * 30)); return }
    if (r.type !== "levels" && r.type !== "choice") return
    var opts = _options(r)
    var i = opts.indexOf(r.value)
    var next = i + dir
    if (wrap) next = (next + opts.length) % opts.length
    if (next < 0 || next >= opts.length) return
    setValue(r, opts[next])
  }

  function setValue(r, value) {
    if (r.type === "levels") {
      if (Model.LEVELS.indexOf(value) === -1) return
      var levels = Object.assign({}, setting("levels", {}))
      levels[r.key] = value
      widgetSettingChanged("levels", levels)
    } else if (r.key === "pollIntervalSec") {
      widgetSettingChanged(r.key, Number(value))
    } else {
      widgetSettingChanged(r.key, value)
    }
  }

  function run(r) {
    switch (r.type) {
    case "toggle": widgetSettingChanged(r.key, !r.value); return
    case "action": break
    default: return
    }
    switch (r.key) {
    case "unmuteAll":
      confirmRequested(Model.fmt(t("confirm.unmuteAll", "Unmute %1 repos? Their items and notifications come back."), mutedCount),
                       t("confirm.unmuteAction", "Unmute"), function() {
        root.widgetSettingChanged("mutedRepos", [])
        root.widgetSettingChanged("mutedCiRepos", [])
      })
      return
    case "account": if (svc) svc.signIn(); return
    case "version":
      if (!svc) return
      if (svc.update) svc.runUpdate()
      else svc.openUrl(Model.REPO_URL + "/releases")
      return
    case "star": if (svc) svc.openRepo(); return
    case "sponsor": if (svc) svc.openSponsor(); return
    }
  }

  function _reveal() {
    var item = repeater.itemAt(cursorRow)
    if (!item) return
    // Bring the section header into view with the first row of a section.
    var top = item.y
    if (cursorRow > 0 && rows[cursorRow - 1].type === "header") {
      var head = repeater.itemAt(cursorRow - 1)
      if (head) top = head.y
    }
    if (top < flick.contentY) flick.contentY = top
    else if (item.y + item.height > flick.contentY + flick.height)
      flick.contentY = Math.min(flick.contentHeight - flick.height, item.y + item.height - flick.height)
  }

  PointerMoveGate { id: pointerGate; referenceItem: flick }

  implicitHeight: Math.min(maxHeight, column.implicitHeight)

  Flickable {
    id: flick
    anchors.fill: parent
    clip: true
    contentHeight: column.implicitHeight
    boundsBehavior: Flickable.StopAtBounds

    Column {
      id: column
      width: flick.width
      spacing: Style.space(2)

      Repeater {
        id: repeater
        model: root.rows

        Loader {
          id: rowLoader
          required property var modelData
          required property int index
          width: column.width
          sourceComponent: modelData.type === "header" ? headerComp : rowComp

          Component {
            id: headerComp
            Item {
              implicitHeight: label.implicitHeight + Style.space(rowLoader.index === 0 ? 6 : 16)
              PanelSectionHeader {
                id: label
                anchors.bottom: parent.bottom
                anchors.bottomMargin: Style.space(4)
                x: Style.space(10)
                width: parent.width - Style.space(20)
                foreground: root.theme ? root.theme.dim : Commons.Color.foreground
                text: rowLoader.modelData.label
              }
            }
          }

          Component {
            id: rowComp
            SettingRow {
              id: settingRow
              readonly property var row: rowLoader.modelData
              theme: root.theme
              title: row.title
              subtitle: row.subtitle || ""
              chevron: row.chevron === true
              hasCursor: root.cursorRow === rowLoader.index
              onHoverMoved: function(m) { if (pointerGate.moved(settingRow, m)) root.setCursor(rowLoader.index) }
              onActivated: {
                root.setCursor(rowLoader.index)
                if (row.type === "toggle" || row.type === "action") root.run(row)
              }

              trailing: Row {
                spacing: 0
                ToggleSwitch {
                  visible: settingRow.row.type === "toggle"
                  checked: settingRow.row.value === true
                  cursorRing: false
                  foreground: root.theme ? root.theme.text : Commons.Color.foreground
                  onToggled: { root.setCursor(rowLoader.index); root.run(settingRow.row) }
                }
                ButtonGroup {
                  visible: settingRow.row.type === "levels" || settingRow.row.type === "choice"
                  focusable: false
                  options: settingRow.row.type === "levels" ? root.levelOptions : (settingRow.row.options || [])
                  value: String(settingRow.row.value)
                  fontSize: Style.font.caption
                  foreground: root.theme ? root.theme.text : Commons.Color.foreground
                  background: Commons.Color.popups.background
                  onChanged: function(v) { root.setCursor(rowLoader.index); root.setValue(settingRow.row, v) }
                }
                Row {
                  visible: settingRow.row.type === "time"
                  spacing: Style.space(4)
                  PanelActionButton {
                    anchors.verticalCenter: parent.verticalCenter
                    iconText: "\u{F0374}"
                    tooltipText: root.t("settings.earlier", "30 min earlier (h)")
                    foreground: root.theme ? root.theme.dim : Commons.Color.foreground
                    hoverColor: root.theme ? root.theme.text : Commons.Color.foreground
                    fontSize: Style.font.iconSmall
                    onClicked: { root.setCursor(rowLoader.index); root.step(settingRow.row, -1) }
                  }
                  PlainText {
                    anchors.verticalCenter: parent.verticalCenter
                    text: String(settingRow.row.value || "")
                    color: root.theme ? root.theme.text : Commons.Color.foreground
                    font.pixelSize: Style.font.body
                    font.features: { "tnum": 1 }
                  }
                  PanelActionButton {
                    anchors.verticalCenter: parent.verticalCenter
                    iconText: "\u{F0415}"
                    tooltipText: root.t("settings.later", "30 min later (l)")
                    foreground: root.theme ? root.theme.dim : Commons.Color.foreground
                    hoverColor: root.theme ? root.theme.text : Commons.Color.foreground
                    fontSize: Style.font.iconSmall
                    onClicked: { root.setCursor(rowLoader.index); root.step(settingRow.row, 1) }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
