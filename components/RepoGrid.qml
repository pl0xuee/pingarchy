import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// Compact chips for repos with CI: a status dot and the short name, worst
// first. Clicking a chip opens that repo's Actions page; the last chip
// jumps to the Repos tab when there are more than fit.
ColumnLayout {
  id: root

  property var svc: null
  property var tr: null
  property var theme: null
  property var glance: ({ watched: [] })
  property int maxChips: 12
  property string title: ""

  signal moreRequested()

  function t(key, fallback) { return tr ? tr.t(key, fallback) : fallback }

  function ciColor(state) {
    if (!theme) return Commons.Color.accent
    switch (state) {
    case "failing": return theme.danger
    case "running": return theme.warning
    default: return theme.success
    }
  }

  readonly property var watched: glance && Array.isArray(glance.watched) ? glance.watched : []
  readonly property var shownChips: watched.slice(0, maxChips)
  readonly property int hidden: Math.max(0, watched.length - shownChips.length)

  readonly property bool hasContent: watched.length > 0
  spacing: Style.space(6)

  PanelSectionHeader {
    Layout.fillWidth: true
    Layout.leftMargin: Style.space(4)
    visible: root.title !== ""
    foreground: root.theme ? root.theme.dim : Commons.Color.foreground
    text: root.title
  }

  Flow {
    Layout.fillWidth: true
    spacing: Style.space(6)

    Repeater {
      model: root.shownChips
      Rectangle {
        id: chip
        required property var modelData
        readonly property color tint: root.ciColor(modelData.ci)
        width: Math.min(chipRow.implicitWidth + Style.space(16), root.width)
        height: chipRow.implicitHeight + Style.space(10)
        radius: height / 2
        color: chipMouse.containsMouse ? Util.alpha(tint, 0.16) : (root.theme ? root.theme.cardFill : Util.alpha(Commons.Color.foreground, 0.04))
        border.width: 1
        border.color: modelData.ci === "passing" ? (root.theme ? root.theme.hairline : Util.alpha(Commons.Color.foreground, 0.12)) : Util.alpha(tint, 0.45)

        Row {
          id: chipRow
          anchors.centerIn: parent
          spacing: Style.space(6)
          Rectangle {
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(7)
            height: width
            radius: width / 2
            color: chip.tint
          }
          PlainText {
            anchors.verticalCenter: parent.verticalCenter
            width: Math.min(implicitWidth, root.width - Style.space(36))
            text: Model.repoShort(chip.modelData.name)
            color: root.theme ? root.theme.text : Commons.Color.foreground
            font.pixelSize: Style.font.caption
          }
        }

        MouseArea {
          id: chipMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: if (root.svc) root.svc.openUrl("https://github.com/" + chip.modelData.name + "/actions")
        }
        PanelToolTip {
          visible: chipMouse.containsMouse
          text: Model.fmt(root.t("glance.chipTip", "%1 · %2 · open Actions"), Model.plain(chip.modelData.name, 140),
                          root.t("repos.ci." + chip.modelData.ci, chip.modelData.ci))
        }
      }
    }

    Rectangle {
      visible: root.hidden > 0
      width: moreText.implicitWidth + Style.space(16)
      height: moreText.implicitHeight + Style.space(10)
      radius: height / 2
      color: "transparent"
      border.width: 1
      border.color: root.theme ? root.theme.hairline : Util.alpha(Commons.Color.foreground, 0.12)
      PlainText {
        id: moreText
        anchors.centerIn: parent
        text: Model.fmt(root.t("glance.more", "+%1 more"), root.hidden)
        color: moreMouse.containsMouse ? Commons.Color.accent : (root.theme ? root.theme.dim : Commons.Color.foreground)
        font.pixelSize: Style.font.caption
      }
      MouseArea {
        id: moreMouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.moreRequested()
      }
    }
  }
}
