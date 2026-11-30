import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// Your repositories: CI state, stars, open issues/PRs, and per-repo mutes.
// Enter opens on GitHub, M mutes everything, c mutes CI only.
Item {
  id: root

  property var svc: null
  property var tr: null
  property var theme: null
  property bool shown: false
  property real maxHeight: Style.space(420)
  property var widgetSettings: ({})

  signal widgetSettingChanged(string key, var value)

  function t(key, fallback) { return tr ? tr.t(key, fallback) : fallback }

  readonly property var mutedRepos: Array.isArray(widgetSettings && widgetSettings.mutedRepos) ? widgetSettings.mutedRepos : []
  readonly property var mutedCiRepos: Array.isArray(widgetSettings && widgetSettings.mutedCiRepos) ? widgetSettings.mutedCiRepos : []

  // Archived repos sink to the bottom; the backend already sorts by push date.
  readonly property var repos: {
    var list = svc ? svc.repos.filter(function(r) { return r && Model.validRepo(r.name) }) : []
    var live = list.filter(function(r) { return !r.archived })
    var archived = list.filter(function(r) { return r.archived })
    return live.concat(archived)
  }

  property int cursorIndex: -1
  property string _cursorName: ""
  readonly property bool editing: false
  readonly property var currentRepo: cursorIndex >= 0 && cursorIndex < repos.length ? repos[cursorIndex] : null
  readonly property string hint: currentRepo ? t("hint.repos", "⏎ open · M mute · c mute CI") : ""

  onReposChanged: {
    if (cursorIndex < 0) return
    for (var i = 0; i < repos.length; i++) if (repos[i].name === _cursorName) { cursorIndex = i; return }
    setCursor(repos.length ? Math.min(cursorIndex, repos.length - 1) : -1)
  }

  function setCursor(i) {
    cursorIndex = i
    _cursorName = i >= 0 && i < repos.length ? repos[i].name : ""
  }

  function reset() {
    setCursor(-1)
    pointerGate.reset()
    list.positionViewAtBeginning()
  }

  function moveCursor(dx, dy) {
    if (dy === 0) return dx === 0
    pointerGate.reset()
    if (repos.length === 0) return false
    if (cursorIndex < 0) {
      if (dy < 0) return false
      setCursor(0)
    } else {
      var next = cursorIndex + dy
      if (next < 0) { setCursor(-1); return false }
      setCursor(Math.min(repos.length - 1, next))
    }
    list.positionViewAtIndex(cursorIndex, ListView.Contain)
    return true
  }

  function activate() { if (currentRepo) openRepo(currentRepo) }
  function back() { return false }

  function textKey(text) {
    if (!currentRepo) return false
    if (text === "M") { toggleMute(currentRepo.name, false); return true }
    if (text === "c") { toggleMute(currentRepo.name, true); return true }
    if (text === "o") { openRepo(currentRepo); return true }
    return false
  }

  function openRepo(repo) {
    if (svc) svc.openUrl("https://github.com/" + repo.name)
  }

  function toggleMute(name, ciOnly) {
    if (!Model.validRepo(name)) return
    var key = ciOnly ? "mutedCiRepos" : "mutedRepos"
    var list = ciOnly ? mutedCiRepos : mutedRepos
    var wasMuted = list.indexOf(name) !== -1
    widgetSettingChanged(key, Model.toggledInList(list, name))
    if (svc) svc.showToast(Model.fmt(wasMuted ? t(ciOnly ? "toast.ciUnmuted" : "toast.unmuted", ciOnly ? "CI unmuted for %1" : "Unmuted %1")
                                              : t(ciOnly ? "toast.ciMuted" : "toast.muted", ciOnly ? "CI muted for %1" : "Muted %1"),
                                     Model.plain(name, 140)))
  }

  function ciColor(state) {
    if (!theme) return Commons.Color.accent
    switch (state) {
    case "failing": return theme.danger
    case "running": return theme.warning
    case "passing": return theme.success
    default: return theme.faint
    }
  }

  PointerMoveGate { id: pointerGate; referenceItem: list }

  readonly property var summary: {
    var live = repos.filter(function(r) { return !r.archived })
    var failing = 0, priv = 0, stars = 0
    for (var i = 0; i < live.length; i++) {
      var r = live[i]
      if (r.private === true) priv++
      if (r.ci === "failing" && mutedCiRepos.indexOf(r.name) === -1) failing++
      stars += Number(r.stars) || 0
    }
    return { live: live.length, failing: failing, priv: priv, stars: stars }
  }

  readonly property real summaryHeight: summaryRow.implicitHeight + Style.space(8)
  implicitHeight: repos.length === 0 ? emptyState.implicitHeight : Math.min(maxHeight, summaryHeight + list.contentHeight)

  // One-line overview above the list.
  RowLayout {
    id: summaryRow
    visible: root.repos.length > 0
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.leftMargin: Style.space(10)
    anchors.rightMargin: Style.space(8)
    spacing: Style.space(10)

    PlainText {
      Layout.fillWidth: true
      text: {
        var s = root.summary
        var parts = [Model.fmt(root.t("repos.count", "%1 repositories"), s.live)]
        if (s.priv > 0) parts.push(Model.fmt(root.t("repos.privateCount", "%1 private"), s.priv))
        return parts.join(" · ")
      }
      color: root.theme ? root.theme.dim : Commons.Color.foreground
      font.pixelSize: Style.font.caption
    }
    PlainText {
      visible: root.summary.failing > 0
      text: Model.fmt(root.t("repos.failingCount", "%1 failing"), root.summary.failing)
      color: root.theme ? root.theme.danger : Commons.Color.urgent
      font.pixelSize: Style.font.caption
      font.bold: true
    }
    PlainText {
      text: "\u{F04CE} " + Commons.I18n.formatNumber(root.summary.stars)
      color: root.theme ? root.theme.star : Commons.Color.accent
      font.pixelSize: Style.font.caption
      font.bold: true
    }
  }

  ColumnLayout {
    id: emptyState
    visible: root.repos.length === 0
    width: parent.width
    spacing: Style.space(6)
    Item { Layout.preferredHeight: Style.space(18) }
    PlainText {
      Layout.alignment: Qt.AlignHCenter
      text: ""
      color: Commons.Color.accent
      font.pixelSize: Style.font.display
    }
    PlainText {
      Layout.alignment: Qt.AlignHCenter
      text: root.svc && root.svc.snapshotLoaded ? root.t("repos.empty", "No repositories yet") : root.t("repos.loading", "Loading repositories…")
      color: root.theme ? root.theme.dim : Commons.Color.foreground
      font.pixelSize: Style.font.body
    }
    Item { Layout.preferredHeight: Style.space(18) }
  }

  ListView {
    id: list
    visible: root.repos.length > 0
    anchors.fill: parent
    anchors.topMargin: root.summaryHeight
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    model: root.repos
    spacing: Style.space(2)
    reuseItems: false  // reused delegates kept stale name widths (elided names)

    delegate: CursorSurface {
      id: row
      required property var modelData
      required property int index
      readonly property bool muted: root.mutedRepos.indexOf(modelData.name) !== -1
      readonly property bool ciMuted: root.mutedCiRepos.indexOf(modelData.name) !== -1
      width: ListView.view.width
      implicitHeight: Math.max(Style.spacing.popupRowHeight, content.implicitHeight + Style.space(8))
      hasCursor: root.cursorIndex === index
      foreground: root.theme ? root.theme.text : Commons.Color.foreground

      MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onPositionChanged: function(m) { if (pointerGate.moved(row, m)) root.setCursor(row.index) }
        onClicked: { root.setCursor(row.index); root.openRepo(row.modelData) }
      }

      RowLayout {
        id: content
        anchors.fill: parent
        anchors.leftMargin: Style.space(10)
        anchors.rightMargin: Style.space(8)
        spacing: Style.space(10)
        opacity: row.muted || row.modelData.archived ? 0.55 : 1

        // CI state dot.
        Rectangle {
          Layout.alignment: Qt.AlignVCenter
          Layout.preferredWidth: Style.space(8)
          Layout.preferredHeight: Style.space(8)
          radius: width / 2
          color: row.modelData.ci === "none" || row.ciMuted ? "transparent" : root.ciColor(row.modelData.ci)
          border.width: row.modelData.ci === "none" || row.ciMuted ? 1 : 0
          border.color: root.theme ? root.theme.faint : Commons.Color.foreground

          PanelToolTip {
            visible: dotMouse.containsMouse
            text: row.ciMuted ? root.t("repos.ciMuted", "CI muted")
                 : root.t("repos.ci." + row.modelData.ci, String(row.modelData.ci))
          }
          MouseArea { id: dotMouse; anchors.fill: parent; anchors.margins: -Style.space(4); hoverEnabled: true; acceptedButtons: Qt.NoButton }
        }

        // Sized by hand: a RowLayout gave the name slightly less than its
        // natural width, eliding short names like "docs".
        Item {
          id: nameRow
          Layout.fillWidth: true
          Layout.alignment: Qt.AlignVCenter
          implicitHeight: nameText.implicitHeight
          readonly property real lockSpace: lockGlyph.visible ? lockGlyph.implicitWidth + Style.space(6) : 0
          readonly property real tagSpace: tagText.visible ? tagText.implicitWidth + Style.space(8) : 0
          PlainText {
            id: nameText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            width: Math.min(Math.ceil(implicitWidth) + 1, Math.max(0, nameRow.width - nameRow.lockSpace - nameRow.tagSpace))
            text: Model.plain(Model.repoShort(row.modelData.name), 100)
            color: row.foreground
            font.pixelSize: Style.font.bodySmall
          }
          PlainText {
            id: lockGlyph
            visible: row.modelData.private === true
            anchors.left: nameText.right
            anchors.leftMargin: Style.space(6)
            anchors.verticalCenter: parent.verticalCenter
            text: "\u{F033E}"
            color: root.theme ? root.theme.faint : row.foreground
            font.pixelSize: Style.font.caption
          }
          PlainText {
            id: tagText
            readonly property string tag: row.modelData.archived ? root.t("repos.archived", "archived")
                                        : row.muted ? root.t("repos.muted", "muted")
                                        : row.ciMuted ? root.t("repos.ciMutedShort", "CI muted") : ""
            visible: tag !== ""
            anchors.left: lockGlyph.visible ? lockGlyph.right : nameText.right
            anchors.leftMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            text: tag
            color: root.theme ? root.theme.faint : row.foreground
            font.pixelSize: Style.font.caption
            font.italic: true
          }
        }

        // Open issues and PRs, then how long ago it was pushed.
        Row {
          Layout.alignment: Qt.AlignVCenter
          spacing: Style.space(10)
          PlainText {
            visible: (Number(row.modelData.openIssues) || 0) > 0
            anchors.verticalCenter: parent.verticalCenter
            text: "\uF41B " + Commons.I18n.formatNumber(row.modelData.openIssues || 0)
            color: root.theme ? root.theme.dim : row.foreground
            font.pixelSize: Style.font.caption
          }
          PlainText {
            visible: (Number(row.modelData.openPrs) || 0) > 0
            anchors.verticalCenter: parent.verticalCenter
            text: "\uF407 " + Commons.I18n.formatNumber(row.modelData.openPrs || 0)
            color: root.theme ? root.theme.dim : row.foreground
            font.pixelSize: Style.font.caption
          }
          PlainText {
            anchors.verticalCenter: parent.verticalCenter
            width: Math.max(implicitWidth, Style.space(28))
            horizontalAlignment: Text.AlignRight
            text: {
              var age = Model.shortAge(row.modelData.pushedAt, root.svc ? root.svc.now : Date.now())
              return age === "now" ? root.t("age.now", "now") : age
            }
            color: root.theme ? root.theme.faint : row.foreground
            font.pixelSize: Style.font.caption
          }
        }

        // Stars, or mute actions while the row has the cursor.
        Row {
          visible: !row.hasCursor
          Layout.alignment: Qt.AlignVCenter
          Layout.minimumWidth: Style.space(44)
          layoutDirection: Qt.RightToLeft
          spacing: Style.space(4)
          PlainText {
            anchors.verticalCenter: parent.verticalCenter
            text: "\u{F04CE}"
            color: root.theme ? root.theme.star : Commons.Color.accent
            font.pixelSize: Style.font.iconSmall
          }
          PlainText {
            anchors.verticalCenter: parent.verticalCenter
            text: Commons.I18n.formatNumber(row.modelData.stars || 0)
            color: row.foreground
            font.pixelSize: Style.font.bodySmall
          }
        }

        Row {
          visible: row.hasCursor
          Layout.alignment: Qt.AlignVCenter
          spacing: Style.space(2)
          PanelActionButton {
            iconText: row.ciMuted ? "\u{F0E1E}" : "\u{F0E1F}"
            tooltipText: row.ciMuted ? root.t("repos.unmuteCi", "Unmute CI (c)") : root.t("repos.muteCi", "Mute CI (c)")
            foreground: row.ciMuted ? Commons.Color.accent : (root.theme ? root.theme.dim : row.foreground)
            hoverColor: row.foreground
            fontSize: Style.font.iconSmall
            onClicked: root.toggleMute(row.modelData.name, true)
          }
          PanelActionButton {
            iconText: row.muted ? "\u{F009B}" : "\u{F009A}"
            tooltipText: row.muted ? root.t("repos.unmute", "Unmute repo (M)") : root.t("repos.mute", "Mute repo (M)")
            foreground: row.muted ? Commons.Color.accent : (root.theme ? root.theme.dim : row.foreground)
            hoverColor: row.foreground
            fontSize: Style.font.iconSmall
            onClicked: root.toggleMute(row.modelData.name, false)
          }
        }
      }
    }
  }
}
