import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// Most-starred repositories as compact one-line rows with a relative bar,
// shown on the Activity tab when nothing new happened.
ColumnLayout {
  id: root

  property var svc: null
  property var tr: null
  property var theme: null
  property int count: 5

  function t(key, fallback) { return tr ? tr.t(key, fallback) : fallback }

  readonly property var repos: Model.topRepos(svc ? svc.repos : [], count)
  readonly property int topStars: repos.length > 0 ? Math.max(1, Number(repos[0].stars) || 0) : 1

  readonly property bool hasContent: repos.length > 0
  spacing: Style.space(2)

  PanelSectionHeader {
    Layout.fillWidth: true
    Layout.leftMargin: Style.space(4)
    Layout.bottomMargin: Style.space(4)
    foreground: root.theme ? root.theme.dim : Commons.Color.foreground
    text: root.t("glance.topRepos", "Top repositories")
  }

  Repeater {
    model: root.repos
    Rectangle {
      id: row
      required property var modelData
      Layout.fillWidth: true
      implicitHeight: Style.spacing.popupRowHeight
      radius: Style.cornerRadius
      color: rowMouse.containsMouse ? (root.theme ? root.theme.badgeFill : Util.alpha(Commons.Color.foreground, 0.08)) : "transparent"

      // Relative popularity, drawn behind the row.
      Rectangle {
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        height: parent.height - Style.space(8)
        width: Math.max(Style.space(4), (parent.width - Style.space(4)) * (Number(row.modelData.stars) || 0) / root.topStars)
        radius: Style.cornerRadius
        color: Util.alpha(root.theme ? root.theme.star : Commons.Color.accent, 0.08)
      }

      RowLayout {
        anchors.fill: parent
        anchors.leftMargin: Style.space(10)
        anchors.rightMargin: Style.space(10)
        spacing: Style.space(8)

        PlainText {
          Layout.fillWidth: true
          text: Model.repoShort(row.modelData.name)
          color: root.theme ? root.theme.text : Commons.Color.foreground
          font.pixelSize: Style.font.bodySmall
        }
        PlainText {
          visible: (Number(row.modelData.forks) || 0) > 0
          text: "\u{F0641} " + Commons.I18n.formatNumber(row.modelData.forks || 0)
          color: root.theme ? root.theme.dim : Commons.Color.foreground
          font.pixelSize: Style.font.caption
        }
        PlainText {
          text: "\u{F04CE} " + Commons.I18n.formatNumber(row.modelData.stars || 0)
          color: root.theme ? root.theme.star : Commons.Color.accent
          font.pixelSize: Style.font.caption
          font.bold: true
        }
      }

      MouseArea {
        id: rowMouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: if (root.svc) root.svc.openUrl("https://github.com/" + row.modelData.name)
      }
    }
  }
}
