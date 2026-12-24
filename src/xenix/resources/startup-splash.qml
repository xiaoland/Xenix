import QtQuick

// Bootstrap splash. Continuous motion must stay in Animator types so the
// scene-graph render thread keeps presenting frames while the GUI thread is busy.
Rectangle {
    id: splash

    width: 640
    height: 380
    color: "#16171a"

    property string stageText: ""
    property string productName: "Xenix"
    property string latinName: ""
    property string tagline: ""
    property string editionText: ""
    property string versionText: ""
    property string displayFamily: Qt.application.font.family
    property string textFamily: Qt.application.font.family

    readonly property int inset: 40

    Image {
        anchors.fill: parent
        source: "startup-splash-art.svg"
        sourceSize.width: width
        sourceSize.height: height
        fillMode: Image.Stretch
        asynchronous: false
        smooth: true
    }

    Image {
        id: mark
        x: splash.inset
        y: 52
        width: 40
        height: 40
        source: "app-icon-on-dark.svg"
        sourceSize.width: 80
        sourceSize.height: 80
        fillMode: Image.PreserveAspectFit
        asynchronous: false
        smooth: true
    }

    Row {
        id: nameRow
        x: splash.inset
        y: mark.y + mark.height + 22
        spacing: 12

        Text {
            id: nameText
            text: splash.productName
            color: "#f4f4f5"
            font.family: splash.displayFamily
            font.pixelSize: 38
            font.weight: Font.DemiBold
            renderType: Text.QtRendering
        }

        Text {
            visible: splash.latinName.length > 0
            anchors.baseline: nameText.baseline
            text: splash.latinName
            color: "#8d9096"
            font.family: splash.textFamily
            font.pixelSize: 20
            font.weight: Font.Normal
            font.letterSpacing: 0.6
            renderType: Text.QtRendering
        }

        Rectangle {
            visible: splash.editionText.length > 0
            anchors.verticalCenter: nameText.verticalCenter
            width: editionLabel.implicitWidth + 14
            height: editionLabel.implicitHeight + 6
            radius: 4
            color: "transparent"
            border.width: 1
            border.color: "#4a4c52"

            Text {
                id: editionLabel
                anchors.centerIn: parent
                text: splash.editionText
                color: "#c3c5ca"
                font.family: splash.textFamily
                font.pixelSize: 12
                font.letterSpacing: 0.4
                renderType: Text.QtRendering
            }
        }
    }

    Text {
        id: taglineText
        x: splash.inset
        y: nameRow.y + nameRow.height + 6
        text: splash.tagline
        color: "#a9acb2"
        font.family: splash.textFamily
        font.pixelSize: 14
        renderType: Text.QtRendering
    }

    Text {
        x: splash.inset
        y: taglineText.y + taglineText.height + 4
        text: splash.versionText
        color: "#6f7278"
        font.family: splash.textFamily
        font.pixelSize: 12
        renderType: Text.QtRendering
    }

    Text {
        x: splash.inset
        y: splash.height - 46
        width: splash.width - splash.inset * 2
        text: splash.stageText
        color: "#a9acb2"
        elide: Text.ElideRight
        font.family: splash.textFamily
        font.pixelSize: 12
        renderType: Text.QtRendering
    }

    Rectangle {
        x: 0
        y: splash.height - 2
        width: splash.width
        height: 2
        color: "#25272c"

        Item {
            anchors.fill: parent
            clip: true

            Rectangle {
                id: pulse
                x: -160
                width: 160
                height: 2
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.0; color: "#00ed6609" }
                    GradientStop { position: 0.5; color: "#ed6609" }
                    GradientStop { position: 1.0; color: "#00ed6609" }
                }
            }

            XAnimator {
                target: pulse
                from: -160
                to: splash.width
                duration: 1400
                loops: Animation.Infinite
                running: true
            }
        }
    }

    Rectangle {
        anchors.fill: parent
        color: "transparent"
        border.width: 1
        border.color: "#2c2e33"
    }
}
