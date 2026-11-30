import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// Full-panel state when Pingarchy cannot show data yet: starting, signed
// out, no token, or the backend stopped. One primary action, Enter runs it.
Item {
  id: root

  property var svc: null
  property var tr: null
  property var theme: null
  property bool hasCursor: false

  signal hoverAction()

  function t(key, fallback) { return tr ? tr.t(key, fallback) : fallback }

  // starting | signin | error
  readonly property string mode: {
    if (!svc) return "starting"
    if (svc.backendFailed) return "error"
    if (!svc.snapshotLoaded || svc.authPending) return "starting"
    if (svc.auth.state === "signed_out" || svc.auth.state === "no_token") return "signin"
    return ""
  }

  readonly property string glyph: mode === "error" ? "\u{F0026}" : (mode === "signin" ? "" : Model.GLYPH)
  readonly property string title: {
    switch (mode) {
    case "error": return t("status.errorTitle", "The background service stopped")
    case "signin": return t("status.signinTitle", "Connect your GitHub account")
    default: return t("status.startingTitle", "Checking GitHub…")
    }
  }
  readonly property string detail: {
    switch (mode) {
    case "error":
      return t("status.errorDetail", "It stopped several times in a row.") + "\n"
             + Model.fmt(t("status.errorLog", "Log: %1"), "~/.local/state/pingarchy/daemon.log")
    case "signin":
      return t("status.signinDetail", "Pingarchy uses your GitHub CLI login. Nothing is stored except what GitHub returns; your token stays with gh.")
    default: return t("status.startingDetail", "Reading your notifications, CI runs and repositories.")
    }
  }
  readonly property string actionText: mode === "error" ? t("status.restart", "Restart service")
                                     : (mode === "signin" ? t("status.signin", "Sign in with GitHub") : "")

  function activate() {
    if (!svc) return
    if (mode === "error") svc.restartBackend()
    else if (mode === "signin") svc.signIn()
  }

  implicitHeight: layout.implicitHeight + Style.space(24)

  ColumnLayout {
    id: layout
    anchors.centerIn: parent
    width: parent.width - Style.space(32)
    spacing: Style.space(8)

    PlainText {
      Layout.alignment: Qt.AlignHCenter
      text: root.glyph
      color: root.mode === "error" ? (root.theme ? root.theme.danger : Commons.Color.urgent) : Commons.Color.accent
      font.pixelSize: Style.font.display
      opacity: root.mode === "starting" ? pulse.value : 1

      QtObject {
        id: pulse
        property real value: 1
        property SequentialAnimation anim: SequentialAnimation {
          running: root.mode === "starting" && root.visible && !Style.reduceMotion
          loops: Animation.Infinite
          onRunningChanged: if (!running) pulse.value = 1
          NumberAnimation { target: pulse; property: "value"; to: 0.35; duration: Style.duration(700); easing.type: Easing.InOutSine }
          NumberAnimation { target: pulse; property: "value"; to: 1; duration: Style.duration(700); easing.type: Easing.InOutSine }
        }
      }
    }

    PlainText {
      Layout.alignment: Qt.AlignHCenter
      Layout.maximumWidth: parent.width
      text: root.title
      color: root.theme ? root.theme.text : Commons.Color.foreground
      font.pixelSize: Style.font.subtitle
      font.bold: true
      horizontalAlignment: Text.AlignHCenter
    }

    PlainText {
      Layout.fillWidth: true
      text: root.detail
      color: root.theme ? root.theme.dim : Commons.Color.foreground
      font.pixelSize: Style.font.caption
      horizontalAlignment: Text.AlignHCenter
      wrapMode: Text.WordWrap
      maximumLineCount: 5
    }

    CursorSurface {
      id: button
      visible: root.actionText !== ""
      Layout.alignment: Qt.AlignHCenter
      Layout.topMargin: Style.space(6)
      implicitWidth: buttonLabel.implicitWidth + Style.space(28)
      implicitHeight: Style.spacing.controlHeight
      bordered: true
      hasCursor: root.hasCursor
      foreground: root.theme ? root.theme.text : Commons.Color.foreground

      PlainText {
        id: buttonLabel
        anchors.centerIn: parent
        text: root.actionText
        color: Commons.Color.accent
        font.pixelSize: Style.font.body
        font.bold: true
      }

      MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onContainsMouseChanged: if (containsMouse) root.hoverAction()
        onClicked: root.activate()
      }
    }
  }
}
