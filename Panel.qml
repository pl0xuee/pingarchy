import QtQuick
import QtQuick.Layouts
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model
import "components"

// Pingarchy bar widget: a radar icon with a count, and a five-tab keyboard
// panel (Inbox, CI, Activity, Repos, Settings). IPC lives in Service.qml so
// several bars never fight over one target.
Panel {
  id: root
  moduleName: Model.PLUGIN_ID
  manageIpc: false

  // Injected by the shell when it hands the widget its own service.
  property var service: null

  // ---------------------------------------------------------- service

  readonly property var sharedService: service ? service
    : (bar && bar.shell && typeof bar.shell.serviceFor === "function" ? bar.shell.serviceFor(Model.PLUGIN_ID) : null)
  readonly property var svc: sharedService ? sharedService : (inlineLoader.item || null)

  // The shell registers plugin services a moment after bar widgets load.
  // Only fall back to a private Service if none shows up, otherwise every
  // bar would briefly start its own backend on each reload.
  property bool _inlineFallback: false
  Timer {
    interval: 3000
    running: !root.sharedService && !root._inlineFallback
    onTriggered: root._inlineFallback = true
  }

  Loader {
    id: inlineLoader
    active: !root.sharedService && root._inlineFallback
    sourceComponent: Component {
      Service {
        active: true
        shell: root.bar ? root.bar.shell : null
        settings: root.settings
        barSessionLocked: root.sessionLocked
      }
    }
  }

  // PluginBarApi.sessionLocked exists from Omarchy 4.6; on 4.5.0 it is
  // undefined and reads as unlocked. Bound before "active" so the service
  // knows the lock state before its backend starts.
  readonly property bool sessionLocked: !!(bar && bar.sessionLocked === true)
  Binding { target: root.sharedService; property: "barSessionLocked"; value: root.sessionLocked; when: root.sharedService !== null }
  Binding { target: root.sharedService; property: "settings"; value: root.settings; when: root.sharedService !== null }
  Binding { target: root.sharedService; property: "active"; value: true; when: root.sharedService !== null }

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }
  function t(key, fallback) { return strings.t(key, fallback) }

  ThemePalette { id: themePalette }

  // ---------------------------------------------------------- state

  property int tabIndex: 0
  property string focusArea: "body"     // hero | tabs | body
  property bool cursorShown: false
  property bool confirmOpen: false
  property string confirmMessage: ""
  property string confirmLabel: ""
  property var _confirmAction: null

  readonly property string stateName: svc ? svc.iconState : "starting"
  readonly property bool usable: svc !== null && svc.snapshotLoaded && svc.hasData && !svc.backendFailed
  readonly property int attention: svc ? Math.max(0, svc.attention) : 0
  readonly property bool showBadge: !(settings && settings.showBadgeCount === false)
  readonly property bool dimIdle: settings && settings.hideWhenIdle === true
  readonly property bool showSponsor: !(settings && settings.showSponsorLink === false)

  readonly property var inboxSections: Model.groupItems(svc ? svc.inbox : [], Model.INBOX_GROUPS)
  readonly property var ciSections: Model.groupItems(svc ? svc.ci : [], ["ci"])
  readonly property var activitySections: Model.groupItems(svc ? svc.activity : [], ["activity"])
  readonly property var ciGlance: Model.ciGlance(svc ? svc.repos : [],
                                                settings && Array.isArray(settings.mutedCiRepos) ? settings.mutedCiRepos : [])
  // unread GitHub notification threads: what Mark all read would mark
  readonly property int inboxUnread: svc ? svc.inbox.filter(function(i) { return i.unread && i.threadId > 0 }).length : 0

  readonly property var tabs: [
    { key: "inbox", label: t("tabs.inbox", "Inbox"), count: svc ? svc.counts.needsYou : 0 },
    { key: "ci", label: t("tabs.ci", "CI"), count: svc ? svc.counts.ci : 0, urgent: svc ? svc.counts.ciDefaultFailing === true : false },
    { key: "activity", label: t("tabs.activity", "Activity"), count: svc ? svc.counts.activityNew : 0 },
    { key: "repos", label: t("tabs.repos", "Repos") },
    { key: "settings", label: t("tabs.settings", "Settings"), icon: "\u{F0493}" }
  ]

  readonly property var content: panel.loadedContent
  readonly property var activeView: content ? (usable || tabIndex === 4 ? content.views[tabIndex] : null) : null

  // Bar icon look per state.
  readonly property color iconColor: {
    switch (stateName) {
    case "urgent": return themePalette.danger
    case "needs": return Commons.Color.accent
    case "error": return themePalette.danger
    case "clear": return dimIdle ? Util.alpha(barForeground, 0.55) : barForeground
    default: return Util.alpha(barForeground, 0.55)   // starting, signin, offline, snoozed
    }
  }
  readonly property string iconGlyph: {
    switch (stateName) {
    case "error": return "\u{F0026}"      // alert
    case "snoozed": return "\u{F009B}"    // bell-off
    case "offline": return "\u{F0164}"    // cloud-off
    default: return Model.GLYPH
    }
  }
  readonly property string badgeText: showBadge && (stateName === "needs" || stateName === "urgent" || stateName === "snoozed")
                                      ? Model.badgeText(attention) : ""

  // ---------------------------------------------------------- actions

  function openConfirm(message, confirmText, action) {
    confirmMessage = message
    confirmLabel = confirmText
    _confirmAction = action
    confirmOpen = true
    Qt.callLater(function() { if (root.content) root.content.confirmCatcher.forceActiveFocus() })
  }

  function closeConfirm(run) {
    var action = _confirmAction
    confirmOpen = false
    _confirmAction = null
    restoreFocus()
    if (run && typeof action === "function") action()
  }

  function restoreFocus() {
    Qt.callLater(function() { if (root.content) root.content.forceActiveFocus() })
  }

  function setTab(index) {
    if (index < 0 || index >= tabs.length) return
    if (tabIndex !== index && activeView) activeView.reset()
    tabIndex = index
    if (tabs[index].key === "activity") markActivitySeen()
  }

  function markActivitySeen() {
    if (svc && svc.counts.activityNew > 0 && svc.accountLogin !== "")
      svc.request("mark_activity_seen", { account: svc.accountLogin }, null, 10000)
  }

  function updateWidgetSetting(key, value) {
    var merged = Object.assign({}, settings || {})
    merged[key] = value
    if (bar && bar.shell && typeof bar.shell.updateEntryInline === "function") bar.shell.updateEntryInline(moduleName, merged)
  }

  function muteRepo(repo) {
    if (!Model.validRepo(repo)) return
    var list = Array.isArray(settings && settings.mutedRepos) ? settings.mutedRepos : []
    if (list.indexOf(repo) !== -1) return
    openConfirm(Model.fmt(t("confirm.muteRepo", "Mute %1? Its issues, CI and activity disappear from Pingarchy. Undo in Repos or Settings."), Model.plain(repo, 140)),
                t("confirm.muteRepoAction", "Mute repo"), function() {
      root.updateWidgetSetting("mutedRepos", list.concat([repo]))
      if (root.svc) root.svc.showToast(Model.fmt(root.t("toast.muted", "Muted %1"), Model.plain(repo, 140)))
    })
  }

  // Confirms, and then marks, exactly the unread threads on screen now:
  // the count asked about is the list sent. Nothing hidden by a filter, and
  // nothing arriving or changing while the dialog is open, is marked.
  function markAllRead() {
    if (!svc) return
    var threads = svc.unreadThreads()
    if (threads.length === 0) return
    var account = svc.accountLogin  // the inbox on screen now; checked again on confirm
    openConfirm(Model.fmt(strings.tn("confirm.markAll", threads.length, "Mark %1 notifications as read on GitHub?"), threads.length),
                t("confirm.markAllAction", "Mark all read"), function() { root.svc.markAllRead(account, threads) })
  }

  // ------------------------------------------------------- key routing

  function moveCursor(dx, dy) {
    if (!cursorShown) {
      cursorShown = true
      focusArea = usable || tabIndex === 4 ? "body" : "status"
      if (activeView) activeView.moveCursor(0, 1)
      return
    }
    if (focusArea === "status") return
    if (focusArea === "tabs") {
      if (dx !== 0) { setTab((tabIndex + dx + tabs.length) % tabs.length); return }
      if (dy > 0) {
        focusArea = "body"
        if (activeView) { activeView.reset(); activeView.moveCursor(0, 1) }
      }
      return
    }
    if (!activeView) { if (dy < 0) focusArea = "tabs"; return }
    var handled = activeView.moveCursor(dx, dy)
    if (!handled && dy < 0) focusArea = "tabs"
    else if (!handled && dx !== 0) setTab((tabIndex + dx + tabs.length) % tabs.length)
  }

  function activateCursor() {
    if (!cursorShown) { cursorShown = true; return }
    if (focusArea === "status") { if (content) content.statusView.activate(); return }
    if (focusArea === "tabs") { focusArea = "body"; if (activeView) activeView.moveCursor(0, 1); return }
    if (activeView) activeView.activate()
  }

  function handleEscape() {
    if (activeView && activeView.back()) return
    if (cursorShown && focusArea === "tabs") { focusArea = "body"; return }
    root.close()
  }

  function handleText(text) {
    if (focusArea === "body" && activeView && activeView.textKey(text)) return
    if (text >= "1" && text <= "5") { setTab(Number(text) - 1); focusArea = "body"; return }
    switch (text) {
    case "r": if (svc) svc.refresh(true); return
    case "A": if (tabs[tabIndex] && tabs[tabIndex].key === "inbox") markAllRead(); return
    case "z": if (svc) svc.snoozeAll(svc.snoozed ? 0 : 60); return
    case "Z": if (svc) svc.snoozeAll(svc.snoozed ? 0 : 480); return
    case "g": if (svc) svc.openUrl(Model.NOTIFICATIONS_URL); return
    }
  }

  // ---------------------------------------------------------- lifecycle

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onOpenedChanged: {
    if (svc) svc.setPanelOpen(opened)
    if (opened) {
      cursorShown = false
      focusArea = "body"
      if (content) for (var i = 0; i < content.views.length; i++) content.views[i].reset()
      if (svc && svc.hasData) svc.refresh(false)
      if (tabs[tabIndex].key === "activity") markActivitySeen()
      Qt.callLater(function() { Qt.callLater(function() { if (root.content) root.content.forceActiveFocus() }) })
    } else if (confirmOpen) {
      closeConfirm(false)
    }
  }

  // ---------------------------------------------------------- bar icon

  TextMetrics {
    id: badgeMetrics
    font.family: root.bar ? root.bar.fontFamily : Style.font.family
    font.pixelSize: Style.bar.iconFont
    text: root.badgeText
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.iconGlyph
    foreground: root.iconColor
    useActiveColor: false
    labelText: vertical ? "" : root.badgeText
    slotSize: Style.bar.iconSlot + (labelText !== "" ? Math.ceil(badgeMetrics.advanceWidth) + Style.space(4) : 0)
    tooltipText: root.opened ? "" : (root.svc ? root.svc.tooltipText : "Pingarchy")
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.MiddleButton) { if (root.svc) root.svc.refresh(true) }
      else if (buttonCode === Qt.RightButton) { if (root.svc) root.svc.snoozeAll(root.svc.snoozed ? 0 : 60) }
      else root.toggle()
    }
  }

  // ---------------------------------------------------------- panel

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(440))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(640))

    content: PanelKeyCatcher {
      id: keyCatcher
      readonly property var views: [inboxView, ciView, activityView, reposView, settingsView]
      property alias confirmCatcher: confirmCatcher
      property alias statusView: statusView
      implicitHeight: chrome.implicitHeight
      anchors.fill: parent
      blocked: root.confirmOpen
      onMoveRequested: function(dx, dy) { root.moveCursor(dx, dy) }
      onActivateRequested: root.activateCursor()
      onCloseRequested: root.handleEscape()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(text, modifiers) {
        if (modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)) return
        root.handleText(text)
      }

      ColumnLayout {
        id: chrome
        anchors.fill: parent
        spacing: Style.space(10)

        // Hero ----------------------------------------------------------------
        PanelHero {
          id: hero
          Layout.fillWidth: true
          foreground: themePalette.text
          title: "Pingarchy"
          meta: {
            var s = root.svc
            if (!s) return ""
            if (s.backendFailed) return root.t("hero.stopped", "Service stopped")
            if (!s.snapshotLoaded || s.authPending) return root.t("hero.starting", "Starting…")
            if (!s.hasData) return root.t("hero.signedOut", "Not signed in")
            var parts = ["@" + Model.plain(s.auth.login, 39)]
            if (s.snoozed) parts.push(Model.fmt(root.t("hero.snoozedUntil", "snoozed until %1"),
                                                Qt.formatTime(new Date(s.quiet.snoozedUntil), Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)))
            else if (s.quietNow) parts.push(root.t("hero.quiet", "quiet hours"))
            else if (root.attention > 0) parts.push(Model.fmt(strings.tn("hero.needsYou", root.attention, "%1 need you"), root.attention))
            else parts.push(root.t("hero.clear", "all clear"))
            return parts.join(" · ")
          }
          iconComponent: Component {
            PlainText {
              text: root.iconGlyph
              color: root.stateName === "clear" || root.stateName === "snoozed" || root.stateName === "starting" ? themePalette.text : root.iconColor
              font.pixelSize: Style.font.display
            }
          }
          trailingControl: Component {
            Row {
              spacing: Style.space(2)
              visible: root.usable
              PanelActionButton {
                iconText: root.svc && root.svc.snoozed ? "\u{F009B}" : "\u{F009A}"
                tooltipText: root.svc && root.svc.snoozed ? root.t("hero.resume", "Resume notifications (z)") : root.t("hero.snooze", "Snooze notifications for 1 hour (z)")
                foreground: root.svc && root.svc.snoozed ? Commons.Color.accent : themePalette.dim
                hoverColor: themePalette.text
                onClicked: if (root.svc) root.svc.snoozeAll(root.svc.snoozed ? 0 : 60)
              }
              PanelActionButton {
                visible: root.inboxUnread > 0
                iconText: "\u{F0C1D}"
                tooltipText: root.t("hero.markAll", "Mark all read (A)")
                foreground: themePalette.dim
                hoverColor: themePalette.text
                onClicked: root.markAllRead()
              }
              PanelActionButton {
                iconText: "\u{F0450}"
                tooltipText: root.t("hero.refresh", "Refresh (r)")
                foreground: themePalette.dim
                hoverColor: themePalette.text
                rotation: root.svc && root.svc.sync.state === "syncing" ? spin.angle : 0
                QtObject {
                  id: spin
                  property real angle: 0
                  property NumberAnimation anim: NumberAnimation {
                    target: spin; property: "angle"; from: 0; to: 360
                    duration: Style.duration(900); loops: Animation.Infinite
                    running: root.opened && root.svc && root.svc.sync.state === "syncing" && !Style.reduceMotion
                  }
                }
                onClicked: if (root.svc) root.svc.refresh(true)
              }
            }
          }
        }

        // Non-blocking problems: offline, rate limited, missing scopes.
        Rectangle {
          id: banner
          readonly property string text: {
            var s = root.svc
            if (!s || !root.usable) return ""
            var now = s.now
            var retry = s.sync.retryAt > now ? Model.fmt(root.t("banner.retry", "retrying in %1"), Model.shortAge(now - (s.sync.retryAt - now), now)) : ""
            if (s.sync.state === "offline") return root.t("banner.offline", "Can't reach GitHub · showing the last sync") + (retry ? " · " + retry : "")
            if (s.sync.state === "rate_limited") return root.t("banner.rateLimited", "GitHub rate limit reached · paused") + (retry ? " · " + retry : "")
            if (s.sync.state === "error" && s.sync.error) return Model.plain(s.sync.error, 140)
            var missing = Array.isArray(s.auth.missing) ? s.auth.missing : []
            if (missing.length > 0) return Model.fmt(root.t("banner.scope", "Limited: run gh auth refresh -s %1 for %2"),
                                                     Model.plain(missing[0].scope, 40), Model.plain(missing[0].feature, 40))
            return ""
          }
          visible: text !== ""
          Layout.fillWidth: true
          implicitHeight: bannerText.implicitHeight + Style.space(10)
          radius: Style.cornerRadius
          color: Util.alpha(themePalette.warning, 0.12)

          PlainText {
            id: bannerText
            anchors.centerIn: parent
            width: parent.width - Style.space(16)
            text: banner.text
            color: themePalette.warning
            font.pixelSize: Style.font.caption
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            maximumLineCount: 2
          }
        }

        TabBar {
          Layout.fillWidth: true
          theme: themePalette
          tabs: root.tabs
          currentIndex: root.tabIndex
          cursorIndex: root.cursorShown && root.focusArea === "tabs" ? root.tabIndex : -1
          onSelected: function(index) { root.setTab(index); root.focusArea = "body" }
        }

        // Views ---------------------------------------------------------------
        Item {
          id: viewStack
          Layout.fillWidth: true
          readonly property real viewMax: Style.space(640) - hero.implicitHeight - Style.space(170)
          readonly property bool showStatus: !root.usable && root.tabIndex !== 4
          implicitHeight: showStatus ? statusView.implicitHeight : (root.activeView ? root.activeView.implicitHeight : 0)
          Layout.preferredHeight: implicitHeight

          StatusView {
            id: statusView
            anchors.fill: parent
            visible: viewStack.showStatus
            svc: root.svc
            tr: strings
            theme: themePalette
            hasCursor: root.cursorShown && root.focusArea === "status"
            onHoverAction: { root.cursorShown = true; root.focusArea = "status" }
          }

          ItemListView {
            id: inboxView
            anchors.fill: parent
            visible: !viewStack.showStatus && root.tabIndex === 0
            shown: root.opened && visible
            svc: root.svc
            tr: strings
            theme: themePalette
            maxHeight: viewStack.viewMax
            sections: root.inboxSections
            emptyGlyph: "\u{F05E0}"
            emptyTitle: root.t("empty.inbox", "Nothing needs you")
            emptyDetail: root.t("empty.inboxDetail", "Reviews, mentions and new issues show up here.")
            emptyExtra: Component {
              InboxOverview {
                svc: root.svc
                tr: strings
                theme: themePalette
                glance: root.ciGlance
                onTabRequested: function(index) { root.setTab(index); root.focusArea = "body" }
              }
            }
            onConfirmRequested: function(message, confirmText, action) { root.openConfirm(message, confirmText, action) }
            onMuteRepoRequested: function(repo) { root.muteRepo(repo) }
          }

          ItemListView {
            id: ciView
            anchors.fill: parent
            visible: !viewStack.showStatus && root.tabIndex === 1
            shown: root.opened && visible
            svc: root.svc
            tr: strings
            theme: themePalette
            maxHeight: viewStack.viewMax
            sections: root.ciSections
            // Known failures you already saw still tint the banner amber.
            emptyTone: root.ciGlance.failing > 0 || root.ciGlance.running > 0 ? "warning" : "success"
            emptyGlyph: root.ciGlance.failing > 0 ? "\u{F0159}" : (root.ciGlance.running > 0 ? "\u{F0996}" : "\u{F05E0}")
            emptyTitle: root.ciGlance.failing > 0 ? root.t("empty.ciQuiet", "No new failures")
                      : (root.ciGlance.running > 0 ? root.t("empty.ciRunning", "Checks running") : root.t("empty.ci", "All checks passing"))
            emptyDetail: Model.fmt(root.t("empty.ciDetail", "%1 watched · %2 failing · %3 running"),
                                   root.ciGlance.watched.length, root.ciGlance.failing, root.ciGlance.running)
            emptyExtra: Component {
              RepoGrid {
                svc: root.svc
                tr: strings
                theme: themePalette
                glance: root.ciGlance
                title: root.t("glance.watched", "Watched repositories")
                onMoreRequested: { root.setTab(3); root.focusArea = "body" }
              }
            }
            onConfirmRequested: function(message, confirmText, action) { root.openConfirm(message, confirmText, action) }
            onMuteRepoRequested: function(repo) { root.muteRepo(repo) }
          }

          ItemListView {
            id: activityView
            anchors.fill: parent
            visible: !viewStack.showStatus && root.tabIndex === 2
            shown: root.opened && visible
            svc: root.svc
            tr: strings
            theme: themePalette
            maxHeight: viewStack.viewMax
            sections: root.activitySections
            emptyGlyph: "\u{F04CE}"
            emptyTone: "star"
            emptyTitle: root.t("empty.activity", "No new activity")
            emptyDetail: root.t("empty.activityDetail", "Stars, forks, followers and sponsors show up here.")
            emptyExtra: Component {
              TopRepos {
                svc: root.svc
                tr: strings
                theme: themePalette
              }
            }
            header: Component {
              ActivityHeader {
                width: ListView.view ? ListView.view.width : activityView.width
                svc: root.svc
                tr: strings
                theme: themePalette
              }
            }
            onConfirmRequested: function(message, confirmText, action) { root.openConfirm(message, confirmText, action) }
            onMuteRepoRequested: function(repo) { root.muteRepo(repo) }
          }

          ReposView {
            id: reposView
            anchors.fill: parent
            visible: !viewStack.showStatus && root.tabIndex === 3
            shown: root.opened && visible
            svc: root.svc
            tr: strings
            theme: themePalette
            maxHeight: viewStack.viewMax
            widgetSettings: root.settings
            onWidgetSettingChanged: function(key, value) { root.updateWidgetSetting(key, value) }
          }

          SettingsView {
            id: settingsView
            anchors.fill: parent
            visible: root.tabIndex === 4
            shown: root.opened && visible
            svc: root.svc
            tr: strings
            theme: themePalette
            maxHeight: viewStack.viewMax
            widgetSettings: root.settings
            onWidgetSettingChanged: function(key, value) { root.updateWidgetSetting(key, value) }
            onConfirmRequested: function(message, confirmText, action) { root.openConfirm(message, confirmText, action) }
          }
        }

        // Hint strip / toast --------------------------------------------------
        PlainText {
          Layout.fillWidth: true
          horizontalAlignment: Text.AlignHCenter
          font.pixelSize: Style.font.caption
          color: root.svc && root.svc.toast !== "" ? themePalette.text
               : (root.svc && root.svc.actionError !== "" ? themePalette.danger : themePalette.faint)
          text: {
            if (root.svc && root.svc.toast !== "") return root.svc.toast
            if (root.svc && root.svc.actionError !== "") return root.svc.actionError
            if (root.cursorShown && root.focusArea === "body" && root.activeView && root.activeView.hint) return root.activeView.hint
            if (!root.usable && root.tabIndex !== 4)
              return statusView.actionText !== "" ? root.t("hints.status", "Enter to continue · 5 settings · Esc close")
                                                  : root.t("hints.statusWait", "5 settings · Esc close")
            return root.t("hints.default", "j/k move · 1–5 tabs · r refresh · z snooze · Esc close")
          }
        }

        // Footer: last sync, API budget, sponsor -------------------------------
        RowLayout {
          Layout.fillWidth: true
          visible: root.usable || root.showSponsor || !!(root.svc && root.svc.update)
          spacing: Style.space(8)

          // Sync health: green when synced, amber offline or rate limited, red on error.
          Rectangle {
            visible: root.usable
            Layout.alignment: Qt.AlignVCenter
            Layout.preferredWidth: Style.space(6)
            Layout.preferredHeight: Style.space(6)
            radius: width / 2
            color: {
              var s = root.svc
              if (!s) return themePalette.faint
              if (s.sync.state === "error") return themePalette.danger
              if (s.sync.state === "offline" || s.sync.state === "rate_limited") return themePalette.warning
              return s.sync.lastSyncAt > 0 ? themePalette.success : themePalette.faint
            }
          }

          PlainText {
            Layout.fillWidth: true
            visible: root.usable
            text: {
              var s = root.svc
              if (!s) return ""
              var parts = []
              // The hero refresh button spins while syncing; the footer keeps
              // the last sync age steady instead of flickering.
              if (s.sync.lastSyncAt <= 0) {
                if (s.sync.state === "syncing") parts.push(root.t("footer.syncing", "Syncing…"))
              } else {
                var age = Model.shortAge(s.sync.lastSyncAt, s.now)
                parts.push(age === "now" ? root.t("footer.syncedNow", "Synced just now") : Model.fmt(root.t("footer.synced", "Synced %1 ago"), age))
              }
              if (s.rate.limit > 0) parts.push(Model.fmt(root.t("footer.api", "API %1/%2"),
                                                         Commons.I18n.formatNumber(s.rate.remaining), Commons.I18n.formatNumber(s.rate.limit)))
              return parts.join(" · ")
            }
            color: themePalette.faint
            font.pixelSize: Style.font.caption
          }
          Item { Layout.fillWidth: true; visible: !root.usable }

          // Shown when a newer release is out; opens the updater terminal.
          PlainText {
            visible: !!(root.svc && root.svc.update)
            text: "\u{F0552} " + Model.fmt(root.t("footer.update", "Update %1"), root.svc && root.svc.update ? root.svc.update.version : "")
            color: updateMouse.containsMouse ? themePalette.text : Commons.Color.accent
            font.pixelSize: Style.font.caption
            font.bold: true
            MouseArea {
              id: updateMouse
              anchors.fill: parent
              anchors.margins: -Style.space(4)
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onClicked: root.svc.runUpdate()
            }
            PanelToolTip {
              visible: updateMouse.containsMouse
              text: root.t("footer.updateTip", "Open the release notes")
            }
          }

          PlainText {
            id: sponsorLink
            visible: root.showSponsor
            text: "\u{F02D1} " + root.t("footer.sponsor", "Sponsor")
            color: sponsorMouse.containsMouse ? themePalette.sponsor : themePalette.dim
            font.pixelSize: Style.font.caption
            MouseArea {
              id: sponsorMouse
              anchors.fill: parent
              anchors.margins: -Style.space(4)
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onClicked: if (root.svc) root.svc.openSponsor()
            }
            PanelToolTip {
              visible: sponsorMouse.containsMouse
              text: root.t("footer.sponsorTip", "Support Pingarchy on GitHub Sponsors")
            }
          }
        }
      }

      // Confirm dialog: takes every key while open.
      Item {
        id: confirmCatcher
        anchors.fill: parent
        visible: root.confirmOpen
        z: 20
        Keys.onPressed: function(event) {
          if (event.key === Qt.Key_Escape) { root.closeConfirm(false); event.accepted = true; return }
          confirmDialog.handleKey(event)
          event.accepted = true
        }

        ConfirmDialog {
          id: confirmDialog
          anchors.fill: parent
          // Always open on Cancel so a repeated Enter cannot confirm.
          onOpenedChanged: if (opened) selectedIndex = 0
          opened: root.confirmOpen
          message: root.confirmMessage
          confirmText: root.confirmLabel
          cancelText: root.t("common.cancel", "Cancel")
          background: Commons.Color.popups.background
          foreground: themePalette.text
          onCanceled: root.closeConfirm(false)
          onConfirmed: root.closeConfirm(true)
        }
      }
    }
  }
}
