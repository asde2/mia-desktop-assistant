import QtQuick

/* Rounded speech bubble with a tail pointing down to the character. */
Item {
    id: b

    property string text: ""
    property bool typing: false
    property bool shown: false
    property bool failed: false
    property real uiScale: 1.0
    property real maxWidth: 400
    property real tipY: 0
    readonly property real pad: 15 * uiScale
    readonly property real padY: 11 * uiScale

    TextMetrics {
        id: metrics
        font: body.font
        text: body.text
    }

    width: Math.ceil(Math.min(maxWidth, metrics.width + pad * 2 + 6))
    height: Math.ceil(body.height + padY * 2 + (typing ? dots.height + 4 : 0))
    visible: opacity > 0.01
    opacity: shown && (text.length > 0 || typing) ? 1.0 : 0.0
    scale: opacity > 0.5 ? 1.0 : 0.94
    transformOrigin: Item.Bottom
    Behavior on opacity { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
    Behavior on scale { NumberAnimation { duration: 200; easing.type: Easing.OutBack } }

    Rectangle {
        anchors.fill: parent
        anchors.margins: -1
        radius: 17 * uiScale
        color: b.failed ? "#ffd9dd" : "#c9d8ef"
        opacity: 0.75
        y: 1
    }

    Rectangle {
        id: card
        anchors.fill: parent
        radius: 16 * uiScale
        gradient: Gradient {
            GradientStop { position: 0.0; color: b.failed ? "#fff2f3" : "#ffffff" }
            GradientStop { position: 1.0; color: b.failed ? "#ffe4e7" : "#eef5ff" }
        }
    }

    Canvas {
        id: tail
        width: 22 * uiScale
        height: 12 * uiScale
        x: b.width / 2 - width / 2
        y: card.height - 1
        onPaint: {
            var ctx = getContext("2d")
            ctx.reset()
            ctx.fillStyle = b.failed ? "#ffe4e7" : "#eef5ff"
            ctx.beginPath()
            ctx.moveTo(0, 0)
            ctx.lineTo(width, 0)
            ctx.lineTo(width / 2, height)
            ctx.closePath()
            ctx.fill()
        }
    }

    Text {
        id: body
        x: b.pad
        y: b.padY
        width: b.width - b.pad * 2
        text: b.text
        visible: b.text.length > 0
        color: b.failed ? "#7c2130" : "#182449"
        font.family: "Segoe UI"
        font.pixelSize: 15 * b.uiScale
        font.weight: Font.Medium
        lineHeight: 1.18
        wrapMode: Text.Wrap
        renderType: Text.NativeRendering
    }

    Row {
        id: dots
        x: b.pad
        y: body.visible ? body.y + body.height + 4 : b.padY
        spacing: 5 * b.uiScale
        visible: b.typing

        Repeater {
            model: 3
            Rectangle {
                width: 7 * b.uiScale
                height: width
                radius: width / 2
                color: "#5a7fc4"
                opacity: 0.35
                SequentialAnimation on opacity {
                    running: b.typing
                    loops: Animation.Infinite
                    PauseAnimation { duration: index * 140 }
                    NumberAnimation { to: 1.0; duration: 260 }
                    NumberAnimation { to: 0.35; duration: 380 }
                    PauseAnimation { duration: 420 - index * 140 }
                }
            }
        }
    }
}
