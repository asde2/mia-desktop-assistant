import QtQuick
import QtQuick.Window
import QtWebEngine

/* The whole pet scene: aura, ground shadow, animated figurine, speech bubble.
   Everything lives inside `stage` (460x620 design units) which is scaled as a
   whole, so changing the pet's size is a single number. */
Item {
    id: root

    // ---- data from Python (bound to the bridge object) --------------------
    property string state: bridge.state       // idle | listening | thinking | speaking | error
    property real energy: bridge.energy       // 0..1 loudness of the current TTS voice
    property real micLevel: bridge.micLevel   // 0..1 recent microphone level
    property bool micOn: bridge.micOn
    property bool voiceOn: bridge.voiceEnabled
    property string bubbleText: bridge.bubbleText
    property bool bubbleVisible: bridge.bubbleVisible
    property bool bubbleTyping: bridge.bubbleTyping
    property string spriteUrl: bridge.spriteUrl
    property string glowUrl: bridge.glowUrl
    property string shadowUrl: bridge.shadowUrl
    property string blinkUrl: bridge.blinkUrl
    property real uiScale: bridge.uiScale
    property bool walking: bridge.walking
    property int walkDir: bridge.walkDir
    property var parallaxUrls: bridge.parallaxUrls
    property var blinkUrls: bridge.blinkUrls
    property var talkUrls: bridge.talkUrls
    property real look: bridge.look
    property real blinkAmount: 0
    property bool forceBlink: bridge.forceBlink
    property bool render3d: bridge.render3d
    property string pet3dUrl: bridge.pet3dUrl

    function frameWeight(index, count) {
        if (count < 2)
            return index === 0 ? 1 : 0
        var pos = (root.look + 1) * 0.5 * (count - 1)
        return Math.max(0, 1 - Math.abs(pos - index))
    }

    readonly property bool speaking: state === "speaking"
    readonly property bool listening: state === "listening"
    readonly property bool thinking: state === "thinking"
    readonly property bool failed: state === "error"

    // ---- animation state --------------------------------------------------
    property real floatOffset: 0
    property real sway: 0
    property real breath: 1.0
    property real tilt: 0
    property real bounce: 0
    property var bars: [0.08, 0.08, 0.08, 0.08, 0.08]
    property real targetTilt: 0
    property real targetAura: 0.16

    width: Math.round(460 * uiScale)
    height: Math.round(620 * uiScale)

    // ---------- 3D character (three.js page, transparent) ----------
    WebEngineView {
        id: chan3d
        objectName: "chan3d"
        visible: root.render3d
        x: 0
        y: 0
        width: root.width
        height: root.height
        url: root.pet3dUrl
        backgroundColor: "transparent"
        focus: false
        settings.localContentCanAccessFileUrls: true
        settings.javascriptEnabled: true
        onLoadingChanged: function(req) {
            console.log("pet3d load:", req.status, req.url)
            // 2 == WebEngineView.LoadSucceeded
            if (req.status === 2)
                bridge.pet3dLoaded()
        }
    }

    Item {
        id: stage
        width: 460
        height: 620
        transformOrigin: Item.TopLeft
        scale: root.uiScale

        // ---------- aura ----------
        Image {
            id: aura
            source: root.glowUrl
            visible: !root.render3d
            width: 480
            height: 480
            anchors.horizontalCenter: parent.horizontalCenter
            y: pet.y + pet.height * 0.34
            fillMode: Image.PreserveAspectFit
            smooth: true
            opacity: 0.16
            Behavior on opacity { NumberAnimation { duration: 420; easing.type: Easing.OutCubic } }
        }

        // ---------- ground shadow ----------
        Image {
            id: ghost
            source: root.shadowUrl
            visible: !root.render3d
            width: 250
            height: 60
            anchors.horizontalCenter: parent.horizontalCenter
            y: pet.y + pet.height - 30
            smooth: true
            opacity: 0.55 - root.bounce * 0.02
            scale: 1.0 - root.bounce * 0.004
        }

        // ---------- the pet ----------
        Item {
            id: pet
            visible: !root.render3d
            width: 340
            height: 406
            x: (stage.width - width) / 2
            y: 202 + root.floatOffset - root.bounce

            transform: [
                Scale {
                    origin.x: pet.width / 2
                    origin.y: pet.height
                    xScale: root.breath * (1 + root.energy * 0.018)
                    yScale: root.breath * (1 + root.energy * 0.026)
                },
                Rotation {
                    origin.x: pet.width / 2
                    origin.y: pet.height * 0.94
                    angle: root.sway + root.tilt
                }
            ]

            // base frame (used when parallax frames are missing)
            Image {
                id: flatSprite
                anchors.fill: parent
                source: root.spriteUrl
                fillMode: Image.PreserveAspectFit
                smooth: true
                mipmap: true
                visible: root.parallaxUrls.length === 0
            }

            // pseudo-3D: cross-faded views generated from the depth map
            Repeater {
                model: root.parallaxUrls
                Image {
                    anchors.fill: parent
                    source: modelData
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                    mipmap: true
                    visible: opacity > 0.004
                    opacity: root.frameWeight(index, root.parallaxUrls.length)
                }
            }

            // speech: chin drops a couple of pixels with the voice loudness
            Repeater {
                model: root.talkUrls
                Image {
                    anchors.fill: parent
                    source: modelData
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                    mipmap: true
                    visible: opacity > 0.004
                    opacity: Math.min(0.9, Math.max(0, (root.energy - 0.12) * 1.6))
                             * root.frameWeight(index, root.talkUrls.length)
                }
            }

            // closed eyelids, generated offline from the same photo
            // (drawn last so a blink always wins over the talking frames)
            Repeater {
                model: root.blinkUrls
                Image {
                    anchors.fill: parent
                    source: modelData
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                    mipmap: true
                    visible: opacity > 0.004
                    opacity: Math.max(root.forceBlink ? 1 : 0, root.blinkAmount)
                             * root.frameWeight(index, root.blinkUrls.length)
                }
            }
        }

        // ---------- blinking ----------
        SequentialAnimation {
            id: blinkAnim
            NumberAnimation { target: root; property: "blinkAmount"; to: 1; duration: 45 }
            PauseAnimation { duration: 55 }
            NumberAnimation { target: root; property: "blinkAmount"; to: 0; duration: 85 }
        }
        Timer {
            id: blinkTimer
            interval: 2800 + Math.random() * 4200
            running: true
            repeat: true
            onTriggered: {
                blinkAnim.restart()
                if (Math.random() < 0.22) {
                    doubleBlink.restart()
                }
                interval = 2800 + Math.random() * 4200
            }
        }
        Timer {
            id: doubleBlink
            interval: 190
            onTriggered: blinkAnim.restart()
        }

        // ---------- mic level bars (visible while listening) ----------
        Row {
            id: meter
            anchors.horizontalCenter: parent.horizontalCenter
            y: pet.y + pet.height - 6
            spacing: 6
            opacity: root.listening ? 0.95 : 0.0
            Behavior on opacity { NumberAnimation { duration: 200 } }

            Repeater {
                model: 5
                Rectangle {
                    width: 5
                    radius: width / 2
                    height: 10 + root.bars[index] * 34
                    color: "#7fd4ff"
                    opacity: 0.85
                    Behavior on height { NumberAnimation { duration: 90 } }
                }
            }
        }

        // ---------- speech bubble ----------
        Bubble {
            id: bubble
            uiScale: 1.0
            text: root.bubbleText
            typing: root.bubbleTyping
            shown: root.bubbleVisible
            failed: root.failed
            tipY: root.render3d ? Math.round(root.height * 0.20) : pet.y + 30
            maxWidth: 410
            anchors.horizontalCenter: parent.horizontalCenter
            y: Math.max(8, tipY - height - 14)
        }

        // ---------- hover dock (right edge) ----------
        Column {
            id: dock
            x: stage.width - 54
            y: 236
            spacing: 9
            opacity: hover.containsMouse ? 1.0 : 0.0
            visible: opacity > 0.01
            Behavior on opacity { NumberAnimation { duration: 180 } }

            DockButton {
                icon: root.micOn ? "mic" : "mic_off"
                accent: root.micOn ? "#8fe3ff" : "#ff8b9a"
                uiScale: 1.0
                tip: root.micOn ? "Выключить микрофон (Ctrl+Alt+M)" : "Включить микрофон (Ctrl+Alt+M)"
                onClicked: bridge.toggleMic()
            }
            DockButton {
                icon: root.voiceOn ? "voice" : "voice_off"
                accent: root.voiceOn ? "#8fe3ff" : "#ff8b9a"
                uiScale: 1.0
                tip: root.voiceOn ? "Выключить голос (Ctrl+Alt+V)" : "Включить голос (Ctrl+Alt+V)"
                onClicked: bridge.toggleVoice()
            }
            DockButton {
                icon: "keyboard"
                uiScale: 1.0
                tip: "Написать текстом"
                onClicked: bridge.requestTextInput()
            }
            DockButton {
                icon: "settings"
                uiScale: 1.0
                tip: "Настройки"
                onClicked: bridge.openSettings()
            }
            DockButton {
                icon: "hide"
                uiScale: 1.0
                tip: "Скрыть"
                onClicked: bridge.hidePet()
            }
        }

        // ---------- input surface ----------
        MouseArea {
            id: hover
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            propagateComposedEvents: false
            cursorShape: Qt.ArrowCursor

            property point pressGlobal
            property real winX: 0
            property real winY: 0
            property bool dragging: false
            // Поглаживание: курсор без нажатия водят по голове туда-сюда.
            property real strokeX: 0
            property int strokeDir: 0
            property int strokes: 0
            property real strokeAt: 0

            function feelStroke(x, y) {
                var now = Date.now()
                var head = y > stage.height * 0.20 && y < stage.height * 0.46
                           && Math.abs(x - stage.width / 2) < stage.width * 0.27
                if (!head || now - strokeAt > 900) {
                    strokes = 0
                    strokeDir = 0
                    strokeX = x
                }
                strokeAt = now
                if (!head || Math.abs(x - strokeX) < 16)
                    return
                var dir = x > strokeX ? 1 : -1
                if (dir !== strokeDir) {
                    strokeDir = dir
                    strokes += 1
                }
                strokeX = x
                if (strokes >= 4) {
                    strokes = 0
                    bridge.petted()
                }
            }

            onPressed: (mouse) => {
                root.forceActiveFocus()
                if (mouse.button === Qt.RightButton) {
                    bridge.openMenu()
                    return
                }
                pressGlobal = mapToGlobal(mouse.x, mouse.y)
                winX = root.Window.window ? root.Window.window.x : 0
                winY = root.Window.window ? root.Window.window.y : 0
                dragging = false
            }
            onPositionChanged: (mouse) => {
                if (!pressed || (mouse.buttons & Qt.LeftButton) === 0) {
                    feelStroke(mouse.x, mouse.y)
                    return
                }
                var g = mapToGlobal(mouse.x, mouse.y)
                var dx = g.x - pressGlobal.x
                var dy = g.y - pressGlobal.y
                if (!dragging && Math.abs(dx) + Math.abs(dy) < 4)
                    return
                dragging = true
                bridge.moveWindow(Math.round(winX + dx), Math.round(winY + dy))
            }
            onReleased: {
                if (dragging)
                    bridge.savePosition()
                dragging = false
            }
            onDoubleClicked: bridge.wake()
        }

        // ---------- idle life ----------
        SequentialAnimation {
            running: true
            loops: Animation.Infinite
            NumberAnimation {
                target: root; property: "floatOffset"; from: 0
                to: root.walking ? -14 : -7
                duration: root.walking ? 240 : 2600
                easing.type: root.walking ? Easing.InOutQuad : Easing.InOutSine
            }
            NumberAnimation {
                target: root; property: "floatOffset"; from: root.walking ? -14 : -7; to: 0
                duration: root.walking ? 240 : 2600
                easing.type: root.walking ? Easing.InOutQuad : Easing.InOutSine
            }
        }
        SequentialAnimation {
            running: true
            loops: Animation.Infinite
            NumberAnimation { target: root; property: "breath"; from: 0.998; to: 1.012; duration: 2100; easing.type: Easing.InOutSine }
            NumberAnimation { target: root; property: "breath"; from: 1.012; to: 0.998; duration: 2100; easing.type: Easing.InOutSine }
        }
        SequentialAnimation {
            running: true
            loops: Animation.Infinite
            NumberAnimation {
                target: root; property: "sway"
                from: root.walking ? -5 : -1.1; to: root.walking ? 5 : 1.1
                duration: root.walking ? 320 : 4200
                easing.type: Easing.InOutSine
            }
            NumberAnimation {
                target: root; property: "sway"
                from: root.walking ? 5 : 1.1; to: root.walking ? -5 : -1.1
                duration: root.walking ? 320 : 4200
                easing.type: Easing.InOutSine
            }
        }

        // ---------- mic level -> bars ----------
        Timer {
            interval: 60
            running: true
            repeat: true
            onTriggered: {
                var b = root.bars.slice(1)
                b.push(root.listening ? Math.min(1, root.micLevel * 1.6) : 0.06)
                root.bars = b
            }
        }
    }

    onStateChanged: {
        if (state === "listening") { targetTilt = -1.4; targetAura = 0.62 }
        else if (state === "thinking") { targetTilt = 2.2; targetAura = 0.34 }
        else if (state === "speaking") { targetTilt = 0; targetAura = 0.5 }
        else if (state === "error") { targetTilt = 0; targetAura = 0.3 }
        else { targetTilt = 0; targetAura = 0.16 }
    }

    Behavior on tilt { NumberAnimation { duration: 380; easing.type: Easing.OutCubic } }
    Behavior on targetAura { NumberAnimation { duration: 420 } }
    tilt: root.walking ? root.walkDir * 3.4 : targetTilt

    Binding {
        target: aura
        property: "opacity"
        value: root.targetAura + root.energy * 0.22
    }

    Behavior on bounce { NumberAnimation { duration: 90; easing.type: Easing.OutQuad } }
    bounce: root.speaking ? root.energy * 7 : 0
}
