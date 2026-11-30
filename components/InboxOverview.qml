import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// What the Inbox shows when nothing needs you: three glance cards (CI,
// stars, repos) that jump to their tabs, then the latest activity.
ColumnLayout {
  id: root

  property var svc: null
  property var tr: null
  property var theme: null
  property var glance: ({ failing: 0, running: 0, passing: 0 })
  property int recentCount: 4

  signal tabRequested(int index)

  function t(key, fallback) { return tr ? tr.t(key, fallback) : fallback }

  readonly property var stats: svc ? (svc.stats || {}) : ({})
  readonly property var liveRepos: svc ? svc.repos.filter(function(r) { return r && !r.archived }) : []
  readonly property int pushedToday: {
    var now = svc ? svc.now : Date.now()
    return liveRepos.filter(function(r) { return now - (Number(r.pushedAt) || 0) < 86400000 }).length
  }
  readonly property var recent: svc ? svc.activity.slice(0, recentCount) : []

  readonly property var cards: {
    var g = glance || {}
    var ci
    if (g.failing > 0) ci = { glyph: "\u{F0159}", tone: "danger", value: g.failing, label: t("glance.failing", "failing") }
    else if (g.running > 0) ci = { glyph: "\u{F0996}", tone: "warning", value: g.running, label: t("glance.running", "running") }
    else ci = { glyph: "\u{F05E0}", tone: "success", value: g.passing, label: t("glance.passing", "passing") }
    ci.tab = 1
    ci.caption = t("glance.ci", "CI")
    var week = Number(stats.starsWeek) || 0
    return [
      ci,
      { tab: 2, caption: t("glance.stars", "Stars"), glyph: "\u{F04CE}", tone: "star", value: Number(stats.stars) || 0,
        label: week > 0 ? Model.fmt(t("stats.week", "+%1 this week"), week) : t("glance.total", "total") },
      { tab: 3, caption: t("glance.repos", "Repos"), glyph: "\u{F0A1F}", tone: "accent", value: liveRepos.length,
        label: Model.fmt(t("glance.pushedToday", "%1 pushed today"), pushedToday) }
    ]
  }

  readonly property bool hasContent: true
  spacing: Style.space(10)

  RowLayout {
    Layout.fillWidth: true
    spacing: Style.space(6)

    Repeater {
      model: root.cards
      Rectangle {
        id: card
        required property var modelData
        readonly property color tint: root.theme ? root.theme.tone(modelData.tone) : Commons.Color.accent
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        implicitHeight: cardCol.implicitHeight + Style.space(16)
        radius: Style.cornerRadius
        color: cardMouse.containsMouse ? Util.alpha(tint, 0.1) : (root.theme ? root.theme.cardFill : Util.alpha(Commons.Color.foreground, 0.04))
        border.width: 1
        border.color: cardMouse.containsMouse ? Util.alpha(tint, 0.4) : (root.theme ? root.theme.hairline : Util.alpha(Commons.Color.foreground, 0.12))

        ColumnLayout {
          id: cardCol
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          anchors.leftMargin: Style.space(10)
          anchors.rightMargin: Style.space(8)
          spacing: Style.space(2)

          PlainText {
            Layout.fillWidth: true
            text: card.modelData.caption
            color: root.theme ? root.theme.faint : Commons.Color.foreground
            font.pixelSize: Style.font.caption
          }
          RowLayout {
            spacing: Style.space(6)
            PlainText {
              text: card.modelData.glyph
              color: card.tint
              font.pixelSize: Style.font.iconSmall
            }
            PlainText {
              text: Commons.I18n.formatNumber(card.modelData.value)
              color: root.theme ? root.theme.text : Commons.Color.foreground
              font.pixelSize: Style.font.title
              font.bold: true
            }
          }
          PlainText {
            Layout.fillWidth: true
            text: card.modelData.label
            color: card.modelData.tone === "danger" || card.modelData.tone === "warning" ? card.tint : (root.theme ? root.theme.dim : Commons.Color.foreground)
            font.pixelSize: Style.font.caption
          }
        }

        MouseArea {
          id: cardMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: root.tabRequested(card.modelData.tab)
        }
      }
    }
  }

  ColumnLayout {
    Layout.fillWidth: true
    visible: root.recent.length > 0
    spacing: Style.space(2)

    PanelSectionHeader {
      Layout.fillWidth: true
      Layout.leftMargin: Style.space(4)
      Layout.bottomMargin: Style.space(4)
      foreground: root.theme ? root.theme.dim : Commons.Color.foreground
      text: root.t("glance.recent", "Recent activity")
    }

    Repeater {
      model: root.recent
      Rectangle {
        id: recentRow
        required property var modelData
        Layout.fillWidth: true
        implicitHeight: Style.spacing.popupRowHeight
        radius: Style.cornerRadius
        color: recentMouse.containsMouse ? (root.theme ? root.theme.badgeFill : Util.alpha(Commons.Color.foreground, 0.08)) : "transparent"

        RowLayout {
          anchors.fill: parent
          anchors.leftMargin: Style.space(10)
          anchors.rightMargin: Style.space(10)
          spacing: Style.space(10)

          PlainText {
            Layout.preferredWidth: Style.space(16)
            horizontalAlignment: Text.AlignHCenter
            text: Model.kindGlyph(recentRow.modelData.kind)
            color: root.theme ? root.theme.tone(Model.itemTone(recentRow.modelData)) : Commons.Color.accent
            font.pixelSize: Style.font.iconSmall
          }
          PlainText {
            Layout.fillWidth: true
            text: {
              var it = recentRow.modelData
              var title = Model.plain(it.title, 140)
              var repo = it.repo ? Model.repoShort(it.repo) : ""
              return repo !== "" && repo !== title ? title + " · " + repo : title
            }
            color: root.theme ? root.theme.text : Commons.Color.foreground
            font.pixelSize: Style.font.bodySmall
          }
          PlainText {
            text: {
              var age = Model.shortAge(recentRow.modelData.updatedAt, root.svc ? root.svc.now : Date.now())
              return age === "now" ? root.t("age.now", "now") : age
            }
            color: root.theme ? root.theme.faint : Commons.Color.foreground
            font.pixelSize: Style.font.caption
          }
        }

        MouseArea {
          id: recentMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: if (root.svc) root.svc.openItem(recentRow.modelData)
        }
      }
    }
  }
}
