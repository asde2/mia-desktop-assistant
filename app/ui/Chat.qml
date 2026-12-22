import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

/* Text chat with the mascot: bubbles, streaming answers, tool log. */
Item {
    id: win
    width: 440
    height: 600

    Rectangle {
        anchors.fill: parent
        color: "#111a2e"
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 0
        spacing: 0

        // ---------- header ----------
        Rectangle {
            Layout.fillWidth: true
            height: 52
            color: "#16233c"

            Rectangle {
                width: 34
                height: 34
                radius: 17
                anchors.left: parent.left
                anchors.leftMargin: 14
                anchors.verticalCenter: parent.verticalCenter
                color: "#1f3c6d"
                border.color: "#5aa7e0"
                border.width: 1

                Image {
                    anchors.fill: parent
                    anchors.margins: 2
                    source: bridge.iconUrl
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                }
            }

            Text {
                anchors.left: parent.left
                anchors.leftMargin: 58
                anchors.verticalCenter: parent.verticalCenter
                text: "Мия"
                color: "#eaf4ff"
                font.pixelSize: 16
                font.weight: Font.DemiBold
            }
            Text {
                anchors.left: parent.left
                anchors.leftMargin: 58
                anchors.top: parent.verticalCenter
                anchors.topMargin: 2
                text: bridge.state === "thinking" ? "думает…"
                    : bridge.state === "speaking" ? "говорит…"
                    : bridge.micOn ? "слушает микрофон" : "микрофон выключен"
                color: "#7fa6d8"
                font.pixelSize: 11
            }

            Text {
                anchors.right: parent.right
                anchors.rightMargin: 16
                anchors.verticalCenter: parent.verticalCenter
                text: "Новый диалог"
                color: bridge.micOn ? "#8fc7ff" : "#8fc7ff"
                font.pixelSize: 12
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: bridge.resetChat()
                }
            }
        }

        // ---------- messages ----------
        ListView {
            id: list
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            model: chatModel
            spacing: 10
            topMargin: 14
            bottomMargin: 14
            leftMargin: 14
            rightMargin: 14

            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            delegate: Item {
                width: list.width - 28
                height: bubble.height
                readonly property bool mine: role === "user"
                readonly property bool tool: role === "tool" || role === "error"

                Rectangle {
                    id: bubble
                    width: Math.min(contentText.implicitWidth + 26, parent.width * 0.86)
                    height: contentText.implicitHeight + 20
                    x: mine ? parent.width - width : 0
                    radius: 14
                    color: mine ? "#2c5aa8" : (tool ? "#1b2740" : "#1a2740")
                    border.color: tool ? "#2f4470" : "transparent"
                    border.width: tool ? 1 : 0

                    Text {
                        id: contentText
                        anchors.fill: parent
                        anchors.margins: 12
                        text: tool ? "⚙ " + model.text : model.text
                        color: tool ? "#8fb4e8" : "#eaf4ff"
                        font.pixelSize: tool ? 12 : 14
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                    }
                }
            }

            onCountChanged: Qt.callLater(function() { positionViewAtEnd() })
        }

        // ---------- input ----------
        Rectangle {
            Layout.fillWidth: true
            height: 62
            color: "#16233c"

            Rectangle {
                id: fieldBox
                anchors.left: parent.left
                anchors.leftMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - 12 - send.width - 24
                height: 40
                radius: 20
                color: "#0f1a2e"
                border.color: input.activeFocus ? "#4f8ed6" : "#24365a"
                border.width: 1

                TextInput {
                    id: input
                    anchors.fill: parent
                    anchors.leftMargin: 16
                    anchors.rightMargin: 12
                    verticalAlignment: TextInput.AlignVCenter
                    color: "#e8f2ff"
                    font.pixelSize: 14
                    selectionColor: "#3c6fbf"
                    clip: true
                    onAccepted: win.send()

                    Text {
                        anchors.fill: parent
                        verticalAlignment: Text.AlignVCenter
                        text: "Напиши Мие…"
                        color: "#5c7396"
                        font.pixelSize: 14
                        visible: input.text.length === 0
                    }
                }
            }

            Rectangle {
                id: send
                anchors.right: parent.right
                anchors.rightMargin: 14
                anchors.verticalCenter: parent.verticalCenter
                width: 40
                height: 40
                radius: 20
                color: input.text.length ? "#2f6fd0" : "#22345a"
                opacity: input.text.length ? 1 : 0.6
                Behavior on color { ColorAnimation { duration: 120 } }

                Text {
                    anchors.centerIn: parent
                    text: "➤"
                    color: "#e8f2ff"
                    font.pixelSize: 16
                }
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: win.send()
                }
            }
        }
    }

    function send() {
        var text = input.text.trim()
        if (!text)
            return
        input.text = ""
        bridge.sendChatText(text)
    }

    Component.onCompleted: input.forceActiveFocus()
}
