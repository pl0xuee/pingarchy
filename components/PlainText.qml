import QtQuick
import qs.Commons

// Every dynamic string renders through this. GitHub titles, logins and repo
// names are attacker-controlled, and PlainText means none of them can ever be
// interpreted as markup.
Text {
  textFormat: Text.PlainText
  elide: Text.ElideRight
  font.family: Style.font.family
  font.pixelSize: Style.font.body
  verticalAlignment: Text.AlignVCenter
  maximumLineCount: wrapMode === Text.NoWrap ? 1 : 4
}
