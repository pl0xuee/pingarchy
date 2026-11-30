import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// Activity tab header: four stat tiles with weekly deltas, then a 30-day
// star sparkline summed across your repos.
Item {
  id: root

  property var svc: null
  property var tr: null
  property var theme: null

  function t(key, fallback) { return tr ? tr.t(key, fallback) : fallback }

  readonly property var stats: svc ? svc.stats : ({})
  readonly property var tiles: {
    var s = stats || {}
    var out = [
      { glyph: "\u{F04CE}", tone: "star", value: s.stars, week: s.starsWeek, label: t("stats.stars", "Stars") },
      { glyph: "", tone: "accent", value: s.forks, week: s.forksWeek, label: t("stats.forks", "Forks") },
      { glyph: "\u{F0014}", tone: "success", value: s.followers, week: s.followersWeek, label: t("stats.followers", "Followers") }
    ]
    if (s.sponsorsAvailable !== false)
      out.push({ glyph: "\u{F02D1}", tone: "sponsor", value: s.sponsors, week: s.sponsorsWeek, label: t("stats.sponsors", "Sponsors") })
    return out
  }

  // Element-wise sum of every repo's 30-day star totals.
  readonly property var totalSpark: {
    var sp = svc ? svc.sparks : ({})
    var sum = []
    for (var repo in sp) {
      var v = sp[repo]
      if (!Array.isArray(v)) continue
      for (var i = 0; i < v.length; i++) sum[i] = (sum[i] || 0) + (Number(v[i]) || 0)
    }
    return sum
  }
  // Totals are cumulative, so the chart is only worth showing when they grew.
  readonly property int sparkGain: totalSpark.length >= 2 ? totalSpark[totalSpark.length - 1] - totalSpark[0] : 0
  readonly property bool hasSpark: sparkGain > 0

  implicitHeight: layout.implicitHeight + Style.space(8)

  ColumnLayout {
    id: layout
    width: parent.width
    spacing: Style.space(8)

    RowLayout {
      Layout.fillWidth: true
      spacing: Style.space(6)

      Repeater {
        model: root.tiles
        Rectangle {
          required property var modelData
          Layout.fillWidth: true
          Layout.preferredWidth: 1
          implicitHeight: tile.implicitHeight + Style.space(14)
          radius: Style.cornerRadius
          color: root.theme ? root.theme.cardFill : Util.alpha(Commons.Color.foreground, 0.04)
          border.width: 1
          border.color: root.theme ? root.theme.hairline : Util.alpha(Commons.Color.foreground, 0.12)

          ColumnLayout {
            id: tile
            anchors.centerIn: parent
            width: parent.width - Style.space(12)
            spacing: Style.space(1)

            RowLayout {
              Layout.alignment: Qt.AlignHCenter
              spacing: Style.space(5)
              PlainText {
                text: modelData.glyph
                color: root.theme ? root.theme.tone(modelData.tone) : Commons.Color.accent
                font.pixelSize: Style.font.iconSmall
              }
              PlainText {
                text: modelData.value === undefined || modelData.value === null ? "–" : Commons.I18n.formatNumber(modelData.value)
                color: root.theme ? root.theme.text : Commons.Color.foreground
                font.pixelSize: Style.font.title
                font.bold: true
              }
            }
            PlainText {
              Layout.alignment: Qt.AlignHCenter
              Layout.maximumWidth: parent.width
              text: modelData.week > 0 ? Model.fmt(root.t("stats.week", "+%1 this week"), Commons.I18n.formatNumber(modelData.week))
                                       : modelData.label
              color: modelData.week > 0 ? (root.theme ? root.theme.success : Commons.Color.accent) : (root.theme ? root.theme.dim : Commons.Color.foreground)
              font.pixelSize: Style.font.caption
            }
          }
        }
      }
    }

    ColumnLayout {
      visible: root.hasSpark
      Layout.fillWidth: true
      spacing: Style.space(2)

      RowLayout {
        Layout.fillWidth: true
        Layout.leftMargin: Style.space(4)
        Layout.rightMargin: Style.space(4)
        PlainText {
          Layout.fillWidth: true
          text: root.t("stats.spark", "Stars · 30 days")
          color: root.theme ? root.theme.faint : Commons.Color.foreground
          font.pixelSize: Style.font.caption
        }
        PlainText {
          text: Model.fmt(root.t("stats.sparkGain", "+%1"), Commons.I18n.formatNumber(root.sparkGain))
          color: root.theme ? root.theme.star : Commons.Color.accent
          font.pixelSize: Style.font.caption
        }
      }

      Canvas {
        id: spark
        Layout.fillWidth: true
        Layout.preferredHeight: Style.space(28)
        Layout.leftMargin: Style.space(2)
        Layout.rightMargin: Style.space(2)
        readonly property var points: Model.sparkPoints(root.totalSpark, width, height)
        readonly property color stroke: root.theme ? root.theme.star : Commons.Color.accent
        onPointsChanged: requestPaint()
        onStrokeChanged: requestPaint()
        onWidthChanged: requestPaint()
        onPaint: {
          var ctx = getContext("2d")
          ctx.reset()
          var p = points
          if (p.length < 2) return
          ctx.beginPath()
          ctx.moveTo(p[0].x, height)
          for (var i = 0; i < p.length; i++) ctx.lineTo(p[i].x, p[i].y)
          ctx.lineTo(p[p.length - 1].x, height)
          ctx.closePath()
          ctx.fillStyle = Qt.rgba(stroke.r, stroke.g, stroke.b, 0.12)
          ctx.fill()
          ctx.beginPath()
          ctx.moveTo(p[0].x, p[0].y)
          for (var j = 1; j < p.length; j++) ctx.lineTo(p[j].x, p[j].y)
          ctx.lineWidth = Math.max(1.5, Style.space(1.5))
          ctx.lineJoin = "round"
          ctx.strokeStyle = stroke
          ctx.stroke()
        }
      }
    }
  }
}
