import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// A sectioned, virtualized list of GitHub items with a keyboard cursor.
// Shared by the Inbox, CI and Activity tabs; `header` adds tab-specific
// content above the list (Activity's stats and sparklines).
Item {
  id: root

  property var svc: null
  property var tr: null
  property var theme: null
  property bool shown: false
  property real maxHeight: Style.space(420)
  property var sections: []          // [{ key, items }]
  property Component header: null
  property string emptyGlyph: Model.GLYPH
  property string emptyTitle: ""
  property string emptyDetail: ""
  property string emptyTone: "success"
  // Tab-specific content under the empty banner (overview, repo grid, …).
  property Component emptyExtra: null
  property bool showRepo: true

  signal confirmRequested(string message, string confirmText, var action)
  signal muteRepoRequested(string repo)

  function t(key, fallback) { return tr ? tr.t(key, fallback) : fallback }

  // Rebuilt only when something visible changed, so a sync that touches
  // nothing here never resets scroll or the cursor.
  property string _sig: ""
  property var rows: []
  onSectionsChanged: {
    var all = []
    for (var i = 0; i < sections.length; i++) all = all.concat(sections[i].items)
    var sig = sections.map(function(s) { return s.key }).join("/") + "#" + Model.signature(all)
    if (sig === _sig) return
    _sig = sig
    rows = Model.flatten(sections)
  }

  readonly property var itemRows: rows.filter(function(r) { return r.row === "item" })
  property string currentKey: ""
  property bool cursorActive: false
  readonly property var currentItem: {
    if (!cursorActive) return null
    for (var i = 0; i < rows.length; i++) if (rows[i].key === currentKey && rows[i].row === "item") return rows[i].item
    return null
  }
  readonly property bool empty: itemRows.length === 0
  readonly property bool editing: false

  readonly property string hint: {
    var it = currentItem
    if (!it) return ""
    var parts = [it.threadId > 0 && it.unread ? t("hint.openRead", "⏎ open + read") : t("hint.open", "⏎ open")]
    parts.push(it.threadId > 0 ? t("hint.read", "m read") : t("hint.dismiss", "m dismiss"))
    if (it.group !== "activity") parts.push(t("hint.snooze", "s snooze"))
    if (it.threadId > 0) parts.push(t("hint.mute", "x mute"))
    if (it.canRerun) parts.push(t("hint.rerun", "R re-run"))
    if (it.canApprove) parts.push(t("hint.approve", "a approve"))
    if (it.repo) parts.push(t("hint.muteRepo", "M mute repo"))
    return parts.join(" · ")
  }

  // Keep the cursor on the same item across rebuilds, else the nearest row.
  onRowsChanged: {
    if (!cursorActive) return
    for (var i = 0; i < itemRows.length; i++) if (itemRows[i].key === currentKey) return
    if (itemRows.length === 0) { cursorActive = false; currentKey = ""; return }
    currentKey = itemRows[Math.min(_lastIndex, itemRows.length - 1)].key
  }
  property int _lastIndex: 0

  function indexOfKey(key) {
    for (var i = 0; i < itemRows.length; i++) if (itemRows[i].key === key) return i
    return -1
  }

  function setCurrent(key) {
    currentKey = key
    cursorActive = true
    _lastIndex = Math.max(0, indexOfKey(key))
  }

  function reset() {
    cursorActive = false
    currentKey = ""
    _lastIndex = 0
    pointerGate.reset()
    list.positionViewAtBeginning()
  }

  function moveCursor(dx, dy) {
    if (dy === 0) return dx === 0
    pointerGate.reset()
    if (itemRows.length === 0) return false
    if (!cursorActive) {
      if (dy < 0) return false
      setCurrent(itemRows[0].key)
      _reveal()
      return true
    }
    var i = indexOfKey(currentKey)
    var next = i + dy
    if (next < 0) { cursorActive = false; return false }
    next = Math.min(itemRows.length - 1, next)
    setCurrent(itemRows[next].key)
    _reveal()
    return true
  }

  function _reveal() {
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].key === currentKey) {
        // Show the section header with the first item of a section.
        var target = i > 0 && rows[i - 1].row === "header" ? i - 1 : i
        list.positionViewAtIndex(target, ListView.Contain)
        if (target !== i) list.positionViewAtIndex(i, ListView.Contain)
        return
      }
    }
  }

  function activate() {
    if (currentItem) runAction(currentItem, "open")
  }

  function back() { return false }

  function textKey(text) {
    var it = currentItem
    if (!it) return false
    switch (text) {
    case "m": runAction(it, "read"); return true
    case "s": runAction(it, "snooze"); return true
    case "S": runAction(it, "snoozeDay"); return true
    case "x": runAction(it, "mute"); return true
    case "R": runAction(it, "rerun"); return true
    case "a": runAction(it, "approve"); return true
    case "M": runAction(it, "muteRepo"); return true
    case "o": runAction(it, "open"); return true
    }
    return false
  }

  function runAction(it, action) {
    if (!it || !svc) return
    // The account this item belongs to: confirmed actions run for it only.
    var account = svc.accountLogin
    switch (action) {
    case "open": svc.openItem(it); break
    case "read":
      if (it.threadId > 0) svc.markRead(it)
      else svc.dismiss(it)
      break
    case "snooze": if (it.group !== "activity") svc.snooze(it, 60); break
    case "snoozeDay": if (it.group !== "activity") svc.snooze(it, 1440); break
    case "mute":
      if (it.threadId > 0)
        confirmRequested(Model.fmt(t("confirm.mute", "Mute “%1” on GitHub and mark it read? You won't get notifications for it again."), Model.plain(it.title, 80)),
                         t("confirm.muteAction", "Mute"), function() { svc.muteThread(it, account) })
      break
    case "rerun":
      if (it.canRerun)
        confirmRequested(Model.fmt(t("confirm.rerun", "Re-run the failed jobs of this run in %1?"), Model.plain(it.repo, 140)),
                         t("confirm.rerunAction", "Re-run"), function() { svc.rerun(it, account) })
      break
    case "approve":
      if (it.canApprove)
        confirmRequested(Model.fmt(t("confirm.approve", "Approve this workflow run from a fork in %1? Its code will run with the workflow's permissions."), Model.plain(it.repo, 140)),
                         t("confirm.approveAction", "Approve"), function() { svc.approve(it, account) })
      break
    case "muteRepo":
      if (Model.validRepo(it.repo)) muteRepoRequested(it.repo)
      break
    }
  }

  PointerMoveGate { id: pointerGate; referenceItem: list }

  implicitHeight: empty ? emptyState.y + emptyState.implicitHeight
                        : Math.min(maxHeight, list.contentHeight)

  // Empty state: header (if any) stays, then a one-line banner and any
  // tab-specific extra content, so the panel never shows a big blank area.
  Loader {
    id: headerLoader
    visible: root.empty
    active: root.empty && root.header !== null
    width: parent.width
    sourceComponent: root.header
  }

  ColumnLayout {
    id: emptyState
    visible: root.empty
    y: headerLoader.item ? headerLoader.item.implicitHeight + Style.space(4) : 0
    width: parent.width
    spacing: Style.space(12)

    StatusBanner {
      Layout.fillWidth: true
      theme: root.theme
      glyph: root.emptyGlyph
      tone: root.theme ? root.theme.tone(root.emptyTone) : Commons.Color.accent
      title: root.emptyTitle
      detail: root.emptyDetail
    }

    Loader {
      id: extraLoader
      Layout.fillWidth: true
      active: root.empty && root.emptyExtra !== null
      // Not item.visible: an item inherits its parent's visibility, so
      // checking it here would keep the loader hidden forever.
      visible: active && item !== null && item.hasContent !== false
      Layout.preferredHeight: visible ? item.implicitHeight : 0
      sourceComponent: root.emptyExtra
    }
  }

  ListView {
    id: list
    visible: !root.empty
    anchors.fill: parent
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    model: root.rows
    spacing: Style.space(2)
    reuseItems: true
    header: root.header
    cacheBuffer: Style.space(200)

    delegate: Loader {
      id: rowLoader
      required property var modelData
      required property int index
      width: ListView.view.width
      sourceComponent: modelData.row === "header" ? headerRow : itemRow

      Component {
        id: headerRow
        Item {
          implicitHeight: label.implicitHeight + Style.space(rowLoader.index === 0 ? 6 : 14)
          PanelSectionHeader {
            id: label
            anchors.bottom: parent.bottom
            anchors.bottomMargin: Style.space(4)
            x: Style.space(10)
            width: parent.width - Style.space(20)
            foreground: root.theme ? root.theme.dim : Commons.Color.foreground
            text: root.t("group." + rowLoader.modelData.group, rowLoader.modelData.group)
          }
        }
      }

      Component {
        id: itemRow
        ItemRow {
          id: rowDelegate
          theme: root.theme
          tr: root.tr
          item: rowLoader.modelData.item
          now: root.svc ? root.svc.now : Date.now()
          showRepo: root.showRepo
          selfLogin: root.svc && root.svc.auth ? String(root.svc.auth.login || "") : ""
          hasCursor: root.cursorActive && root.currentKey === rowLoader.modelData.key
          onHoverMoved: function(m) { if (pointerGate.moved(rowDelegate, m)) root.setCurrent(rowLoader.modelData.key) }
          onActivated: { root.setCurrent(rowLoader.modelData.key); root.runAction(rowLoader.modelData.item, "open") }
          onActionRequested: function(action) { root.runAction(rowLoader.modelData.item, action) }
        }
      }
    }
  }
}
