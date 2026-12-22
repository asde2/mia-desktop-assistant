import QtQuick

/* Round hover button with vector icons (no icon fonts involved). */
Item {
    id: btn
    property string icon: "mic"        // mic | mic_off | keyboard | settings | hide
    property string tip: ""
    property color accent: "#bfe8ff"
    property real uiScale: 1.0
    signal clicked()

    width: 40 * uiScale
    height: 40 * uiScale
    scale: area.containsMouse ? 1.12 : 1.0
    Behavior on scale { NumberAnimation { duration: 140; easing.type: Easing.OutBack } }

    Rectangle {
        anchors.fill: parent
        radius: width / 2
        color: area.containsMouse ? "#2f5296" : "#1a2c56"
        opacity: area.containsMouse ? 0.96 : 0.86
        border.color: Qt.rgba(btn.accent.r, btn.accent.g, btn.accent.b, 0.75)
        border.width: area.containsMouse ? 1.4 : 0.8
        Behavior on opacity { NumberAnimation { duration: 140 } }
    }

    Item {
        id: glyph
        anchors.centerIn: parent
        width: 20 * btn.uiScale
        height: 20 * btn.uiScale
        opacity: 0.92

        // ---- microphone ----
        Item {
            anchors.fill: parent
            visible: btn.icon === "mic" || btn.icon === "mic_off"
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                y: 1
                width: 7 * btn.uiScale
                height: 11 * btn.uiScale
                radius: width / 2
                color: "#e8f6ff"
            }
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                y: 9 * btn.uiScale
                width: 13 * btn.uiScale
                height: 9 * btn.uiScale
                radius: width / 2
                color: "transparent"
                border.color: "#e8f6ff"
                border.width: 1.6 * btn.uiScale
            }
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                y: 17 * btn.uiScale
                width: 2 * btn.uiScale
                height: 3 * btn.uiScale
                color: "#e8f6ff"
            }
            Rectangle {
                visible: btn.icon === "mic_off"
                anchors.centerIn: parent
                width: 22 * btn.uiScale
                height: 2.2 * btn.uiScale
                radius: 2
                color: "#ff8b9a"
                rotation: -45
            }
        }

        // ---- keyboard ----
        Item {
            anchors.fill: parent
            visible: btn.icon === "keyboard"
            Rectangle {
                anchors.centerIn: parent
                width: 20 * btn.uiScale
                height: 13 * btn.uiScale
                radius: 3 * btn.uiScale
                color: "transparent"
                border.color: "#e8f6ff"
                border.width: 1.6 * btn.uiScale
            }
            Row {
                anchors.centerIn: parent
                spacing: 2 * btn.uiScale
                Repeater {
                    model: 3
                    Rectangle {
                        width: 2.4 * btn.uiScale
                        height: 2.4 * btn.uiScale
                        radius: 1
                        color: "#e8f6ff"
                    }
                }
            }
        }

        // ---- settings (gear) ----
        Item {
            anchors.fill: parent
            visible: btn.icon === "settings"
            Repeater {
                model: 6
                Rectangle {
                    x: 9 * btn.uiScale
                    y: 9 * btn.uiScale
                    width: 2.6 * btn.uiScale
                    height: 9 * btn.uiScale
                    radius: 1.4
                    color: "#e8f6ff"
                    transformOrigin: Item.Top
                    rotation: index * 60
                }
            }
            Rectangle {
                anchors.centerIn: parent
                width: 15 * btn.uiScale
                height: 15 * btn.uiScale
                radius: width / 2
                color: "transparent"
                border.color: "#e8f6ff"
                border.width: 1.8 * btn.uiScale
            }
            Rectangle {
                anchors.centerIn: parent
                width: 4.5 * btn.uiScale
                height: 4.5 * btn.uiScale
                radius: width / 2
                color: "#e8f6ff"
            }
        }

        // ---- hide (dash) ----
        Item {
            anchors.fill: parent
            visible: btn.icon === "hide"
            Rectangle {
                anchors.centerIn: parent
                width: 15 * btn.uiScale
                height: 2.2 * btn.uiScale
                radius: 2
                color: "#e8f6ff"
            }
        }

        // ---- speaker ----
        Item {
            anchors.fill: parent
            visible: btn.icon === "voice" || btn.icon === "voice_off"
            Rectangle {
                x: 1
                y: 6 * btn.uiScale
                width: 4 * btn.uiScale
                height: 8 * btn.uiScale
                color: "#e8f6ff"
            }
            Rectangle {
                x: 4 * btn.uiScale
                y: 2 * btn.uiScale
                width: 7 * btn.uiScale
                height: 16 * btn.uiScale
                radius: 2 * btn.uiScale
                color: "#e8f6ff"
            }
            Rectangle {
                visible: btn.icon === "voice"
                x: 12 * btn.uiScale
                y: 4 * btn.uiScale
                width: 6 * btn.uiScale
                height: 12 * btn.uiScale
                radius: width / 2
                color: "transparent"
                border.color: "#e8f6ff"
                border.width: 1.5 * btn.uiScale
            }
            Rectangle {
                visible: btn.icon === "voice_off"
                anchors.centerIn: parent
                width: 22 * btn.uiScale
                height: 2.2 * btn.uiScale
                radius: 2
                color: "#ff8b9a"
                rotation: -45
            }
        }
    }

    MouseArea {
        id: area
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: btn.clicked()
    }
}
