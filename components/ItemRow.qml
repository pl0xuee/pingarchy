import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// One GitHub item: tone glyph, title, "repo#n · age · detail · actor" meta line, and
// a reason chip that turns into action buttons while the row has the cursor.
// Visual state comes only from hasCursor (never containsMouse), per the
// CursorSurface contract; hover is routed through the view's PointerMoveGate.
CursorSurface {
  id: root

  property var theme: null
  property var tr: null
  property var item: ({})
  property real now: Date.now()
  property bool showRepo: true
  property string selfLogin: ""

  signal activated()
  signal hoverMoved(var mouse)
  signal actionRequested(string action)

  readonly property color fg: theme ? theme.text : Commons.Color.foreground
  readonly property color toneColor: theme ? theme.tone(Model.itemTone(item)) : Commons.Color.accent
  readonly property bool unread: item && item.unread === true

  function t(key, fallback) { return tr ? tr.t(key, fallback) : fallback }

  readonly property string metaText: {
    var it = item || {}
    var parts = []
    if (showRepo && it.repo) {
      var repo = Model.plain(it.repo, 140)
      var short = repo.indexOf("/") !== -1 ? repo.split("/")[1] : repo
      parts.push(it.number > 0 ? short + "#" + it.number : short)
    }
    // Age goes before the free-form detail so eliding never hides it, and
    // your own login is noise on your own runs.
    var age = Model.shortAge(it.updatedAt, now)
    if (age !== "") parts.push(age === "now" ? t("age.now", "now") : age)
    if (it.detail) parts.push(Model.plain(it.detail, 120))
    var actor = it.actor ? Model.plain(it.actor, 39) : ""
    if (actor !== "" && actor.toLowerCase() !== selfLogin.toLowerCase()) parts.push(actor)
    return parts.join(" · ")
  }

  readonly property var actions: {
    var it = item || {}
    var out = []
    if (it.canApprove) out.push({ key: "approve", glyph: "\u{F0513}", tip: t("action.approve", "Approve run (a)") })
    if (it.canRerun) out.push({ key: "rerun", glyph: "\u{F0450}", tip: t("action.rerun", "Re-run failed jobs (R)") })
    out.push({ key: "read", glyph: "\u{F012C}", tip: it.threadId > 0 ? t("action.read", "Mark read (m)") : t("action.dismiss", "Dismiss (m)") })
    if (it.group !== "activity") out.push({ key: "snooze", glyph: "\u{F04B2}", tip: t("action.snooze", "Snooze 1 hour (s)") })
    return out
  }

  foreground: fg
  implicitHeight: Math.max(Style.spacing.popupRowHeight + Style.space(10), content.implicitHeight + Style.space(14))

  MouseArea {
    id: mouse
    anchors.fill: parent
    hoverEnabled: true
    cursorShape: Qt.PointingHandCursor
    onPositionChanged: function(m) { root.hoverMoved(m) }
    onClicked: root.activated()
  }

  RowLayout {
    id: content
    anchors.fill: parent
    anchors.leftMargin: Style.space(10)
    anchors.rightMargin: Style.space(8)
    spacing: Style.space(10)

    Item {
      Layout.preferredWidth: Style.space(20)
      Layout.fillHeight: true

      PlainText {
        anchors.centerIn: parent
        text: Model.kindGlyph(root.item ? root.item.kind : "")
        color: root.toneColor
        font.pixelSize: Style.font.icon
      }

      // Unread marker: a small accent dot on the glyph's corner.
      Rectangle {
        visible: root.unread
        width: Style.space(5)
        height: width
        radius: width / 2
        color: Commons.Color.accent
        x: parent.width - width + Style.space(2)
        y: parent.height / 2 - Style.space(9)
      }
    }

    ColumnLayout {
      Layout.fillWidth: true
      Layout.alignment: Qt.AlignVCenter
      spacing: Style.space(2)

      PlainText {
        Layout.fillWidth: true
        text: Model.plain(root.item ? root.item.title : "", 300)
        color: root.fg
        font.pixelSize: Style.font.body
        font.bold: root.unread
      }

      PlainText {
        Layout.fillWidth: true
        visible: text !== ""
        text: root.metaText
        color: root.theme ? root.theme.dim : root.fg
        font.pixelSize: Style.font.caption
      }
    }

    // Reason chip (resting) ...
    Rectangle {
      id: chip
      readonly property string label: root.t("chip." + (root.item ? root.item.kind : ""), "")
      visible: !root.hasCursor && label !== ""
      Layout.alignment: Qt.AlignVCenter
      implicitWidth: chipText.implicitWidth + Style.space(12)
      implicitHeight: chipText.implicitHeight + Style.space(5)
      radius: Math.min(height / 2, Style.cornerRadius)
      color: Util.alpha(root.toneColor, 0.15)

      PlainText {
        id: chipText
        anchors.centerIn: parent
        text: chip.label
        color: root.toneColor
        font.pixelSize: Style.font.caption
      }
    }

    // ... or actions while the row has the cursor.
    Row {
      visible: root.hasCursor
      Layout.alignment: Qt.AlignVCenter
      spacing: Style.space(2)

      Repeater {
        model: root.actions
        PanelActionButton {
          required property var modelData
          iconText: modelData.glyph
          tooltipText: modelData.tip
          foreground: root.theme ? root.theme.dim : root.fg
          hoverColor: root.fg
          fontSize: Style.font.iconSmall
          onClicked: root.actionRequested(modelData.key)
        }
      }
    }
  }
}
