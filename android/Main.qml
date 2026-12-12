import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ApplicationWindow {
    id: window
    visible: true
    width: 420; height: 860
    title: "视频下载器"
    color: backgroundColor
    readonly property color backgroundColor: "#f5f7fa"
    readonly property color surface: "#ffffff"
    readonly property color ink: "#202d3d"
    readonly property color muted: "#596b80"
    readonly property color accent: "#45658a"
    readonly property color accentPressed: "#29425e"
    readonly property color borderColor: "#dce4ed"
    readonly property color selectedColor: "#dfe9f5"
    readonly property color disabledSurface: "#eaf0f5"
    readonly property color disabledAccent: "#91a3b8"
    readonly property color progressTrack: "#e2e9f1"
    // One layout owns all system insets. Header, pages and bottom navigation
    // are explicit siblings so framework padding cannot count the bars twice.
    topPadding: 0; bottomPadding: 0; leftPadding: 0; rightPadding: 0
    property real previewSafeTop: 0
    property real previewSafeBottom: 0
    property real previewSafeLeft: 0
    property real previewSafeRight: 0
    property bool previewKeyboardVisible: false
    readonly property int inset: width < 360 ? 16 : 24
    readonly property int headerHeight: 56
    readonly property int navigationHeight: 72
    readonly property int iconSize: 24
    readonly property int pageTitleSize: width < 360 ? 22 : 24
    readonly property int gap: 16
    readonly property int controlHeight: 48
    readonly property int progressHeight: 8
    readonly property int progressCycleDuration: 1100
    readonly property int metadataTextSize: 14
    readonly property int compactGap: gap / 2
    readonly property var preference: downloadApp.options || ({})
    readonly property var previewData: downloadApp.preview || ({})
    readonly property var taskList: downloadApp.tasks || []
    readonly property string audioAction: preference.audioFormat === "original" ? "提取原始音轨" :
        "提取 " + (preference.audioFormat || "mp3").toUpperCase()
    property bool showOptions: false
    property bool showTasks: false
    function choose(field, value) {
        let profile = Object.assign({}, preference)
        if (value === null || value === "") delete profile[field]
        else profile[field] = value
        downloadApp.options = profile
    }
    function toggle(values, item) {
        return values.indexOf(item) >= 0 ? values.filter(v => v !== item) : values.concat([item])
    }
    function thumbnail(url) {
        if (!url) return ""
        return Qt.platform.os === "android" ? "image://preview/" +
            Qt.btoa(url).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "") : url
    }
    function singleLine(text) {
        return (text || "").replace(/\s+/g, " ").trim()
    }
    font.pixelSize: 16
    palette.text: ink
    palette.windowText: ink
    palette.highlight: selectedColor
    palette.highlightedText: ink

    component LineIcon: Canvas {
        property string kind: "arrow"
        property color stroke: window.ink
        implicitWidth: 24; implicitHeight: 24
        onKindChanged: requestPaint()
        onStrokeChanged: requestPaint()
        onPaint: {
            const c = getContext("2d")
            c.reset(); c.scale(width / 24, height / 24)
            c.strokeStyle = stroke; c.lineWidth = 1.7; c.lineCap = "round"; c.lineJoin = "round"
            c.beginPath()
            if (kind === "options") {
                c.moveTo(3, 7); c.lineTo(7, 7); c.moveTo(12, 7); c.lineTo(21, 7)
                c.moveTo(3, 17); c.lineTo(13, 17); c.moveTo(18, 17); c.lineTo(21, 17)
                c.moveTo(12, 7); c.arc(9.5, 7, 2.5, 0, 2 * Math.PI)
                c.moveTo(18, 17); c.arc(15.5, 17, 2.5, 0, 2 * Math.PI)
            } else if (kind === "audio") {
                c.moveTo(10, 17); c.lineTo(10, 5); c.lineTo(20, 3); c.lineTo(20, 15)
                c.moveTo(10, 9); c.lineTo(20, 7)
                c.moveTo(10, 17); c.ellipse(4, 15, 6, 4)
                c.moveTo(20, 15); c.ellipse(14, 13, 6, 4)
            } else if (kind === "settings") {
                // Eight teeth communicate settings; the old crosshair meant location.
                for (let i = 0; i < 32; ++i) {
                    const r = (i % 4 === 0 || i % 4 === 3) ? 9.5 : 7.5
                    const angle = (i * 11.25 - 90) * Math.PI / 180
                    const x = 12 + r * Math.cos(angle), y = 12 + r * Math.sin(angle)
                    if (i === 0) c.moveTo(x, y); else c.lineTo(x, y)
                }
                c.closePath(); c.moveTo(15, 12); c.arc(12, 12, 3, 0, Math.PI * 2)
            } else if (kind === "library") {
                c.roundedRect(3, 4, 4, 16, 1, 1); c.roundedRect(9, 4, 4, 16, 1, 1)
                c.moveTo(15, 5); c.lineTo(19, 4); c.lineTo(22, 19); c.lineTo(18, 20); c.closePath()
            } else if (kind === "refresh") {
                c.arc(12, 12, 8, -Math.PI * 0.8, Math.PI * 0.8)
                c.moveTo(4, 6); c.lineTo(4, 2); c.lineTo(8, 2)
            } else if (kind === "trash") {
                c.moveTo(4, 6); c.lineTo(20, 6); c.moveTo(9, 3); c.lineTo(15, 3)
                c.moveTo(6, 6); c.lineTo(7, 21); c.lineTo(17, 21); c.lineTo(18, 6)
                c.moveTo(10, 10); c.lineTo(10, 17); c.moveTo(14, 10); c.lineTo(14, 17)
            } else if (kind === "paste") {
                c.roundedRect(6, 5, 12, 16, 2, 2); c.roundedRect(9, 2, 6, 5, 1, 1)
                c.moveTo(9, 11); c.lineTo(15, 11); c.moveTo(9, 15); c.lineTo(15, 15)
            } else if (kind === "download") {
                c.roundedRect(4, 3, 16, 18, 3, 3)
                c.moveTo(12, 6); c.lineTo(12, 15); c.moveTo(8, 11); c.lineTo(12, 15); c.lineTo(16, 11)
            } else {
                c.moveTo(12, 19); c.lineTo(12, 5); c.moveTo(6, 11); c.lineTo(12, 5); c.lineTo(18, 11)
            }
            c.stroke()
        }
    }
    component OutlinedSurface: Item {
        id: panel
        property color color: window.surface
        property color outlineColor: window.borderColor
        property real outlineWidth: 1
        property real radius: 12
        // Keep fill and outline separate: combined rounded Rectangle borders
        // lose straight edge segments on the Android emulator's GPU path.
        Rectangle {
            anchors.fill: parent
            radius: panel.radius
            color: panel.outlineWidth > 0 ? panel.outlineColor : panel.color
        }
        Rectangle {
            anchors.fill: parent; anchors.margins: panel.outlineWidth
            visible: panel.outlineWidth > 0
            radius: Math.max(0, panel.radius - panel.outlineWidth)
            color: panel.color
        }
    }
    component ActionButton: Button {
        id: action
        property bool primary: false
        property bool quiet: false
        implicitHeight: window.controlHeight
        leftPadding: 16; rightPadding: 16
        font.pixelSize: 16
        Accessible.name: action.text
        Accessible.role: Accessible.Button
        contentItem: Text {
            text: action.text; font: action.font
            color: !action.enabled ? window.muted : action.primary ? "white" : action.quiet ? window.accent : window.ink
            horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        background: OutlinedSurface {
            radius: 8
            color: !action.enabled ? window.disabledSurface : action.primary ? (action.down ? window.accentPressed : window.accent) : action.quiet ? "transparent" : window.surface
            outlineWidth: action.quiet || action.primary ? 0 : 1
            outlineColor: action.activeFocus ? window.accent : window.borderColor
        }
    }
    component ProgressLine: ProgressBar {
        id: line
        from: 0; to: 1; implicitHeight: window.progressHeight
        background: Rectangle { radius: height / 2; color: window.progressTrack }
        contentItem: Item {
            clip: true
            Rectangle {
                visible: !line.indeterminate
                width: parent.width * line.visualPosition
                height: parent.height; radius: height / 2; color: window.accent
            }
            Rectangle {
                id: movingFill
                visible: line.indeterminate
                width: parent.width * .35; height: parent.height
                radius: height / 2; color: window.accent
                NumberAnimation on x {
                    running: line.visible && line.indeterminate
                    loops: Animation.Infinite
                    from: -movingFill.width; to: movingFill.parent.width
                    duration: window.progressCycleDuration
                }
            }
        }
    }
    component EditField: TextField {
        implicitHeight: window.controlHeight
        leftPadding: 12; rightPadding: 12
        selectByMouse: true
        color: window.ink; placeholderTextColor: window.muted
        Accessible.name: placeholderText
        background: OutlinedSurface { radius: 8; outlineColor: parent.activeFocus ? window.accent : window.borderColor }
    }
    component PreferenceRow: RowLayout {
        id: pref
        required property string label
        required property string key
        required property var codes
        required property var choices
        Layout.fillWidth: true; spacing: window.compactGap
        Label { text: pref.label; Layout.preferredWidth: 64; color: window.muted }
        FormatSelect {
            Layout.fillWidth: true; Layout.preferredWidth: 1
            model: pref.choices
            currentIndex: Math.max(0, pref.codes.indexOf(window.preference[pref.key]))
            onActivated: window.choose(pref.key, currentIndex === 0 ? null : pref.codes[currentIndex])
        }
    }
    component FormatSelect: ComboBox {
        id: combo
        implicitHeight: window.controlHeight
        wheelEnabled: false
        leftPadding: 12; rightPadding: 30
        font.pixelSize: 16
        Accessible.name: combo.displayText
        Accessible.role: Accessible.ComboBox
        contentItem: Text {
            text: combo.displayText; font: combo.font; color: window.ink
            verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight
        }
        background: OutlinedSurface {
            color: window.surface; radius: 8
            outlineColor: combo.activeFocus ? window.accent : window.borderColor
        }
        indicator: Canvas {
            x: combo.width - 24; y: (combo.height - height) / 2
            width: 12; height: 8
            onPaint: {
                const c = getContext("2d"); c.reset()
                c.strokeStyle = window.ink; c.lineWidth = 1.6
                c.beginPath(); c.moveTo(1, 1); c.lineTo(6, 6); c.lineTo(11, 1); c.stroke()
            }
        }
        delegate: ItemDelegate {
            width: combo.width; height: window.controlHeight
            text: modelData
            palette.text: window.ink
            background: Rectangle { color: highlighted ? window.selectedColor : window.surface }
            highlighted: combo.highlightedIndex === index
        }
        popup: Popup {
            y: combo.height + 4; width: combo.width; padding: 4
            implicitHeight: contentItem.implicitHeight + 8
            contentItem: ListView {
                clip: true; implicitHeight: Math.min(contentHeight, window.controlHeight * 5)
                model: combo.popup.visible ? combo.delegateModel : null
                currentIndex: combo.highlightedIndex
                ScrollIndicator.vertical: ScrollIndicator {}
            }
            background: OutlinedSurface { radius: 8 }
        }
    }
    Item {
        id: appHeader
        anchors.top: parent.top; anchors.left: parent.left; anchors.right: parent.right
        height: implicitHeight; z: 2
        objectName: "appHeader"
        readonly property real safeTop: Math.max(SafeArea.margins.top, window.previewSafeTop)
        readonly property real safeLeft: Math.max(SafeArea.margins.left, window.previewSafeLeft)
        readonly property real safeRight: Math.max(SafeArea.margins.right, window.previewSafeRight)
        implicitHeight: window.headerHeight + safeTop
        Item {
            id: headerBody
            objectName: "headerBody"
            x: appHeader.safeLeft; y: appHeader.safeTop
            width: parent.width - appHeader.safeLeft - appHeader.safeRight
            height: window.headerHeight
            Label {
                anchors.left: parent.left; anchors.leftMargin: window.inset
                anchors.verticalCenter: parent.verticalCenter
                text: "视频下载器"; font.pixelSize: 18; font.weight: Font.DemiBold; color: window.ink
            }
            ActionButton {
                anchors.right: parent.right; anchors.rightMargin: window.compactGap
                anchors.verticalCenter: parent.verticalCenter
                visible: (downloadApp.page === 0 || downloadApp.page === 1) && window.taskList.length > 0
                text: "任务 " + window.taskList.length
                quiet: true
                onClicked: {
                    Qt.inputMethod.hide()
                    window.showTasks = !window.showTasks
                    if (window.showTasks) transferScroll.contentItem.contentY = 0
                }
            }
        }
    }
    Rectangle {
        id: appFooter
        anchors.bottom: parent.bottom; anchors.left: parent.left; anchors.right: parent.right
        height: visible ? implicitHeight : 0; z: 2
        objectName: "appFooter"
        readonly property real safeBottom: Math.max(SafeArea.margins.bottom, window.previewSafeBottom)
        readonly property real safeLeft: Math.max(SafeArea.margins.left, window.previewSafeLeft)
        readonly property real safeRight: Math.max(SafeArea.margins.right, window.previewSafeRight)
        implicitHeight: window.navigationHeight + safeBottom
        // Navigation does not compete with the input method on short displays.
        visible: !Qt.inputMethod.visible && !window.previewKeyboardVisible
        color: window.surface
        Rectangle { anchors.top: parent.top; width: parent.width; height: 1; color: window.borderColor }
        RowLayout {
            id: navigationRow
            objectName: "navigationRow"
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.leftMargin: appFooter.safeLeft + 8; anchors.rightMargin: appFooter.safeRight + 8
            height: window.navigationHeight; spacing: 4
            Repeater {
                model: [{label: "下载", icon: "download", page: 0}, {label: "提取 MP3", icon: "audio", page: 1},
                        {label: "作品", icon: "library", page: 3}, {label: "设置", icon: "settings", page: 2}]
                delegate: Button {
                    id: nav
                    required property var modelData
                    required property int index
                    objectName: "navigation" + modelData.page
                    Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredWidth: 1
                    padding: 0
                    Accessible.name: modelData.label
                    checkable: true
                    checked: downloadApp.page === modelData.page
                    onClicked: {
                        linkField.focus = false; Qt.inputMethod.hide()
                        window.showOptions = false; window.showTasks = false
                        downloadApp.page = modelData.page
                        if (modelData.page === 3) downloadApp.refreshLibrary()
                    }
                    contentItem: Item {
                        Column {
                            anchors.centerIn: parent
                            spacing: 5
                            LineIcon {
                                anchors.horizontalCenter: parent.horizontalCenter
                                width: window.iconSize; height: window.iconSize
                                kind: nav.modelData.icon; stroke: nav.checked ? window.accent : window.ink
                            }
                            Text {
                                anchors.horizontalCenter: parent.horizontalCenter
                                text: nav.modelData.label; font.pixelSize: 12; font.weight: nav.checked ? Font.DemiBold : Font.Normal
                                color: nav.checked ? window.accent : window.muted
                            }
                        }
                    }
                    background: Rectangle {
                        anchors.fill: parent; anchors.margins: 6; radius: 10
                        color: nav.checked ? window.selectedColor : nav.down ? window.disabledSurface : "transparent"
                    }
                }
            }
        }
    }
    ScrollView {
        id: transferScroll
        objectName: "transferScroll"
        visible: downloadApp.page === 0 || downloadApp.page === 1
        anchors.fill: parent
        anchors.topMargin: appHeader.height; anchors.bottomMargin: appFooter.height
        contentWidth: availableWidth
        leftPadding: window.inset + Math.max(SafeArea.margins.left, window.previewSafeLeft); rightPadding: window.inset + Math.max(SafeArea.margins.right, window.previewSafeRight)
        topPadding: window.height < 500 ? 12 : downloadApp.hasTask || window.showOptions || window.showTasks ? 20 : 44; bottomPadding: 24
        clip: true
        ColumnLayout {
            width: transferScroll.availableWidth
            spacing: window.gap
            ColumnLayout {
                Layout.fillWidth: true; spacing: window.compactGap
                visible: window.showTasks && window.taskList.length > 0
                RowLayout {
                    Layout.fillWidth: true
                    ActionButton {
                        text: downloadApp.queuePaused ? "继续队列" : "暂停队列"
                        primary: true; onClicked: downloadApp.pauseQueue(!downloadApp.queuePaused)
                    }
                    Item { Layout.fillWidth: true }
                    ActionButton { text: "清空等待"; quiet: true; onClicked: downloadApp.clearQueue() }
                }
                Repeater {
                    model: parent.visible ? window.taskList : []
                    delegate: ColumnLayout {
                        required property var modelData
                        required property int index
                        id: pending
                        Layout.fillWidth: true; spacing: 0
                        Label {
                            text: pending.modelData.title; color: window.ink
                            Layout.fillWidth: true; elide: Text.ElideMiddle; textFormat: Text.PlainText
                        }
                        Label {
                            visible: !!pending.modelData.error
                            text: pending.modelData.error || ""; color: window.muted; font.pixelSize: window.metadataTextSize
                            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            ActionButton {
                                quiet: true; text: pending.modelData.error ? "重试" : "置顶"
                                enabled: !!pending.modelData.error || pending.index > 0
                                onClicked: downloadApp.editQueue(pending.modelData.id, pending.modelData.error ? "retry" : "first")
                            }
                            ActionButton {
                                visible: !pending.modelData.error && pending.index + 1 < window.taskList.length
                                quiet: true; text: "置底"; onClicked: downloadApp.editQueue(pending.modelData.id, "last")
                            }
                            Item { Layout.fillWidth: true }
                            ActionButton { quiet: true; text: "移除"; onClicked: downloadApp.editQueue(pending.modelData.id, "remove") }
                        }
                        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: window.borderColor }
                    }
                }
            }
            Label {
                visible: window.height >= 500 && !downloadApp.hasTask && !window.showOptions && !(window.showTasks && window.taskList.length)
                Layout.fillWidth: true; Layout.bottomMargin: 8
                text: downloadApp.page === 1 ? window.audioAction : "你好，今天想保存什么？"
                horizontalAlignment: Text.AlignHCenter
                font.pixelSize: window.pageTitleSize; font.weight: Font.Medium; color: window.ink
                wrapMode: Text.Wrap
            }
            OutlinedSurface {
                Layout.fillWidth: true; implicitHeight: window.height < 560 ? 132 : 156
                color: window.surface; radius: 20
                outlineColor: linkField.activeFocus ? window.accent : window.borderColor
                ColumnLayout {
                    anchors.fill: parent; anchors.margins: 12; spacing: 4
                    TextArea {
                        id: linkField
                        objectName: "linkField"
                        Layout.fillWidth: true; Layout.fillHeight: true
                        text: downloadApp.link
                        onTextChanged: if (text !== downloadApp.link) downloadApp.link = text
                        placeholderText: "输入或粘贴链接"
                        color: window.ink; placeholderTextColor: window.muted
                        wrapMode: TextEdit.Wrap; selectByMouse: true; clip: true
                        padding: 4; font.pixelSize: 16
                        background: Item {}
                        onActiveFocusChanged: if (activeFocus) transferScroll.contentItem.contentY = 0
                        Accessible.name: downloadApp.page === 1 ? window.audioAction + " 的作品链接" : "视频链接"
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Button {
                            implicitWidth: 44; implicitHeight: 44
                            Accessible.name: "下载选项"
                            onClicked: { Qt.inputMethod.hide(); window.showTasks = false; window.showOptions = !window.showOptions }
                            contentItem: LineIcon { kind: "options"; stroke: window.showOptions ? window.accent : window.ink }
                            background: Rectangle { color: window.showOptions ? window.selectedColor : "transparent"; radius: 22 }
                        }
                        Item { Layout.fillWidth: true }
                        Button {
                            implicitWidth: 44; implicitHeight: 44
                            Accessible.name: "粘贴链接"
                            enabled: !downloadApp.storageBusy
                            onClicked: downloadApp.paste()
                            contentItem: LineIcon { kind: "paste" }
                            background: Rectangle { color: "transparent"; radius: 22 }
                        }
                        Button {
                            implicitWidth: 44; implicitHeight: 44
                            Accessible.name: downloadApp.page === 1 ? "开始" + window.audioAction : "开始下载"
                            enabled: !downloadApp.storageBusy
                            onClicked: { linkField.focus = false; Qt.inputMethod.hide(); window.showOptions = false; downloadApp.start() }
                            contentItem: LineIcon { kind: "arrow"; stroke: "white" }
                            background: Rectangle { color: parent.enabled ? window.accent : window.disabledAccent; radius: 22 }
                        }
                    }
                }
            }
            ColumnLayout {
                id: optionsSection
                visible: window.showOptions
                Layout.fillWidth: true; spacing: window.compactGap
                readonly property bool videoMode: downloadApp.page === 0
                readonly property var photos: window.previewData.images || []
                readonly property var parts: window.previewData.parts || []
                readonly property var selectedPhotos: window.preference.indices ? window.preference.indices.split(",") : []
                PreferenceRow {
                    visible: optionsSection.videoMode; key: "asset"; label: "保存"
                    codes: ["all","video","cover","images","live","music"]
                    choices: ["完整作品","仅视频","仅封面","仅图片","仅实况","仅配乐"]
                }
                PreferenceRow {
                    visible: optionsSection.videoMode && (!window.preference.asset || window.preference.asset === "video")
                    key: "quality"; label: "画质"
                    codes: [0,2160,1440,1080,720]; choices: ["自动最佳","最高 2160p","最高 1440p","最高 1080p","最高 720p"]
                }
                CheckBox {
                    visible: optionsSection.videoMode && (!window.preference.asset || window.preference.asset === "video")
                    text: "优先高帧率"; checked: !!window.preference.fps
                    onToggled: window.choose("fps", checked ? true : null)
                }
                PreferenceRow {
                    visible: optionsSection.videoMode && (!window.preference.asset || window.preference.asset === "video")
                    key: "subtitle"; label: "字幕"
                    codes: ["off","srt","vtt","txt"]; choices: ["不下载","SRT","VTT","TXT"]
                }
                PreferenceRow {
                    visible: optionsSection.videoMode && !!window.preference.subtitle
                    key: "lang"; label: "语言"
                    codes: ["auto"].concat(window.previewData.subtitles || [])
                    choices: ["自动选择"].concat(window.previewData.subtitles || [])
                }
                PreferenceRow {
                    visible: !optionsSection.videoMode; key: "audioFormat"; label: "音频"
                    codes: ["mp3","original","aac","flac"]; choices: ["MP3","原始音轨","AAC","FLAC"]
                }
                CheckBox {
                    text: "这次重新下载已有文件"; checked: !!window.preference.force
                    onToggled: window.choose("force", checked ? true : null)
                }
                ActionButton {
                    Layout.fillWidth: true; text: "预览作品"; enabled: !downloadApp.busy && !!downloadApp.platform
                    onClicked: { linkField.focus = false; Qt.inputMethod.hide(); downloadApp.inspect() }
                }
                Label {
                    visible: !!window.previewData.title
                    text: window.previewData.title || ""; textFormat: Text.PlainText; wrapMode: Text.Wrap
                    Layout.fillWidth: true; maximumLineCount: 3; elide: Text.ElideRight
                }
                Label {
                    visible: !!text; color: window.muted; font.pixelSize: window.metadataTextSize
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: [window.previewData.author, (window.previewData.heights || []).map(h => h + "p").join(" / "),
                           optionsSection.photos.length ? optionsSection.photos.length + " 张图片" : "",
                           window.previewData.music ? "有配乐" : ""].filter(v => !!v).join(" · ")
                }
                Image {
                    visible: !!window.previewData.thumbnail && !optionsSection.photos.length
                    source: visible ? window.thumbnail(window.previewData.thumbnail) : ""
                    sourceSize: Qt.size(480, 270); asynchronous: true; fillMode: Image.PreserveAspectFit
                    Layout.fillWidth: true; Layout.preferredHeight: window.controlHeight * 3
                }
                Label {
                    visible: photoList.visible
                    text: optionsSection.selectedPhotos.length ? "已选 " + optionsSection.selectedPhotos.length + " 张" : "默认全部 · 点选需要的图片"
                    color: window.muted; font.pixelSize: window.metadataTextSize
                }
                ListView {
                    id: photoList
                    visible: optionsSection.videoMode && optionsSection.photos.length > 0
                            && ["all","images","live"].indexOf(window.preference.asset || "all") >= 0
                    Layout.fillWidth: true; Layout.preferredHeight: window.controlHeight * 3
                    orientation: ListView.Horizontal; clip: true; spacing: window.compactGap
                    model: optionsSection.photos
                    delegate: Button {
                        id: photo
                        objectName: "choosePhoto" + number
                        required property var modelData
                        readonly property string number: String(modelData.index)
                        readonly property bool chosen: optionsSection.selectedPhotos.indexOf(number) >= 0
                        width: window.controlHeight * 2; height: photoList.height
                        Accessible.name: "图片 " + number + (chosen ? " 已选" : "")
                        padding: 4
                        background: OutlinedSurface { radius: 8; outlineWidth: photo.chosen ? 2 : 1; outlineColor: photo.chosen ? window.accent : window.borderColor }
                        contentItem: ColumnLayout {
                            Image {
                                id: photoImage
                                Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredHeight: 1; Layout.preferredWidth: 1
                                source: photo.visible ? window.thumbnail(photo.modelData.url) : ""; sourceSize: Qt.size(240, 240)
                                asynchronous: true; fillMode: Image.PreserveAspectFit
                                Label {
                                    anchors.centerIn: parent; visible: photoImage.status === Image.Error || photoImage.status === Image.Loading
                                    text: photoImage.status === Image.Error ? "暂无预览" : "加载中"
                                    color: window.muted; font.pixelSize: 13
                                }
                            }
                            Label {
                                Layout.alignment: Qt.AlignHCenter; font.pixelSize: window.metadataTextSize
                                text: (photo.chosen ? "已选 " : "") + photo.number + (photo.modelData.live ? " 实况" : "")
                                color: photo.chosen ? window.accent : window.muted
                            }
                        }
                        onClicked: window.choose("indices", window.toggle(optionsSection.selectedPhotos, number).join(","))
                    }
                }
                ColumnLayout {
                    visible: optionsSection.parts.length > 0; Layout.fillWidth: true
                    property var chosenParts: []
                    id: partOptions
                    onVisibleChanged: chosenParts = []
                    Label {
                        Layout.fillWidth: true
                        text: (window.previewData.playlist_limit ? "最多预览 " + window.previewData.playlist_limit + " 集 · " : "") +
                              "已选 " + partOptions.chosenParts.length + " / " + optionsSection.parts.length
                        color: window.muted; font.pixelSize: window.metadataTextSize
                    }
                    ListView {
                        model: optionsSection.parts; Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(contentHeight, window.controlHeight * 4); clip: true
                        delegate: CheckBox {
                            required property var modelData
                            width: ListView.view.width; height: window.controlHeight
                            text: "P" + modelData.index + " · " + window.singleLine(modelData.title)
                            checked: partOptions.chosenParts.indexOf(modelData.url) >= 0
                            enabled: checked || partOptions.chosenParts.length < 64
                            onToggled: partOptions.chosenParts = window.toggle(partOptions.chosenParts, modelData.url)
                        }
                    }
                    ActionButton {
                        Layout.fillWidth: true; text: "下载已选分集"; enabled: partOptions.chosenParts.length > 0
                        onClicked: {
                            downloadApp.link = partOptions.chosenParts.join("\n")
                            window.showOptions = false
                            downloadApp.start()
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    ActionButton { text: "重置"; quiet: true; onClicked: downloadApp.options = ({}) }
                    Item { Layout.fillWidth: true }
                    ActionButton {
                        text: "开始"; primary: true; enabled: !!downloadApp.platform && !downloadApp.storageBusy
                        onClicked: { window.showOptions = false; downloadApp.start() }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                ActionButton {
                    visible: !!downloadApp.mayLogin
                    text: "网页登录"; quiet: true; enabled: !downloadApp.busy && !downloadApp.storageBusy
                    onClicked: downloadApp.login()
                }
                Item { Layout.fillWidth: true }
                ActionButton {
                    objectName: "localVideoButton"
                    visible: downloadApp.page === 1
                    text: "选择本地视频"; quiet: true
                    enabled: !downloadApp.busy && !downloadApp.storageBusy
                    onClicked: { Qt.inputMethod.hide(); downloadApp.chooseLocalVideo() }
                }
            }
            RowLayout {
                visible: window.taskList.length > 0 && !window.showTasks
                Layout.fillWidth: true
                ActionButton {
                    text: "查看任务 " + window.taskList.length; quiet: true; Layout.fillWidth: true
                    onClicked: { window.showTasks = true; transferScroll.contentItem.contentY = 0 }
                }
                ActionButton { visible: !!downloadApp.queuePaused; text: "继续"; primary: true; onClicked: downloadApp.pauseQueue(false) }
            }
            Label {
                visible: !!downloadApp.queueStatus; text: downloadApp.queueStatus
                color: window.muted; wrapMode: Text.Wrap; Layout.fillWidth: true
            }
            OutlinedSurface {
                visible: downloadApp.hasTask
                Layout.fillWidth: true
                implicitHeight: taskBody.implicitHeight + 32
                radius: 12
                ColumnLayout {
                    id: taskBody
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.margins: 16; spacing: 12
                    Label { text: downloadApp.title; textFormat: Text.PlainText; font.pixelSize: 18; font.weight: Font.DemiBold; wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight; Layout.fillWidth: true }
                    Label { text: downloadApp.status; textFormat: Text.PlainText; color: window.muted; wrapMode: Text.Wrap; Layout.fillWidth: true }
                    ProgressLine {
                        visible: downloadApp.taskBusy || downloadApp.complete
                        Layout.fillWidth: true
                        value: Math.max(0, downloadApp.progress)
                        indeterminate: downloadApp.taskBusy && downloadApp.progress < 0
                    }
                    Label { visible: !!downloadApp.details; text: downloadApp.details; color: window.muted; font.pixelSize: 14; wrapMode: Text.Wrap; Layout.fillWidth: true }
                    RowLayout {
                        visible: downloadApp.complete; Layout.fillWidth: true; spacing: 8
                        ActionButton { text: "查看"; onClicked: downloadApp.openResult(); Layout.fillWidth: true }
                        ActionButton { text: "分享"; onClicked: downloadApp.shareResult(); Layout.fillWidth: true }
                    }
                    ActionButton {
                        visible: downloadApp.page === 0 && downloadApp.complete && downloadApp.canExtractLast
                        text: "导出 MP3"; Layout.fillWidth: true; enabled: !downloadApp.busy && !downloadApp.storageBusy
                        onClicked: downloadApp.extractLastAudio()
                    }
                    RowLayout {
                        visible: downloadApp.taskBusy
                        Layout.fillWidth: true
                        ActionButton {
                            visible: !!downloadApp.canPause; text: "暂停"; Layout.fillWidth: true
                            onClicked: downloadApp.pauseQueue(true)
                        }
                        ActionButton { text: "取消"; Layout.fillWidth: true; onClicked: downloadApp.cancel() }
                    }
                }
            }
        }
    }
    ScrollView {
        id: libraryScroll
        objectName: "libraryScroll"
        property bool selecting: false
        property var selection: []
        readonly property bool trash: category.currentIndex === 8
        function clearSelection() {
            selecting = false
            selection = []
        }
        readonly property var filteredItems: {
            const query = librarySearch.text.trim().toLocaleLowerCase()
            const categoryId = category.currentIndex
            const kind = ["", "", "video", "gallery", "image", "audio", "subtitle"][categoryId]
            const criterion = ["", "size", "duration", "height"][sortBy.currentIndex]
            const hashes = {}
            const rows = downloadApp.libraryItems
            if (categoryId === 7) rows.forEach(item => {
                if (!item.trashed && item.sha256) hashes[item.sha256] = (hashes[item.sha256] || 0) + 1
            })
            return rows.filter(function(item) {
                if (!!item.trashed !== trash || (categoryId === 1 && !item.favorite)) return false
                if (categoryId === 7 && !(hashes[item.sha256] > 1)) return false
                if (kind && item.kind !== kind) return false
                return !query || [item.title, item.details, item.platform, item.author, item.group, item.tags]
                    .join(" ").toLocaleLowerCase().indexOf(query) >= 0
            }).sort(function(a,b) {
                if (!!a.pinned !== !!b.pinned) return a.pinned ? -1 : 1
                return criterion ? (b[criterion] || 0) - (a[criterion] || 0) : 0
            })
        }
        readonly property int resultCount: filteredItems.length
        visible: downloadApp.page === 3
        anchors.fill: parent; anchors.topMargin: appHeader.height; anchors.bottomMargin: appFooter.height; contentWidth: availableWidth
        leftPadding: window.inset + Math.max(SafeArea.margins.left, window.previewSafeLeft); rightPadding: window.inset + Math.max(SafeArea.margins.right, window.previewSafeRight); topPadding: 20; bottomPadding: 24
        clip: true
        ColumnLayout {
            width: libraryScroll.availableWidth; spacing: window.gap
            RowLayout {
                Layout.fillWidth: true
                Label { text: "我的作品"; font.pixelSize: window.pageTitleSize; font.weight: Font.DemiBold; Layout.fillWidth: true }
                ActionButton {
                    text: libraryScroll.selecting ? "取消" : "多选"; quiet: true
                    onClicked: {
                        if (libraryScroll.selecting) libraryScroll.clearSelection()
                        else libraryScroll.selecting = true
                    }
                }
                ActionButton {
                    text: libraryScroll.selecting ? "全选" : "刷新"; quiet: true
                    onClicked: {
                        if (libraryScroll.selecting) libraryScroll.selection = libraryScroll.filteredItems.map(row => row.id)
                        else downloadApp.refreshLibrary()
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                TextField {
                    id: librarySearch
                    objectName: "librarySearch"
                    Layout.fillWidth: true; implicitHeight: window.controlHeight
                    placeholderText: "搜索作品、作者、分类或标签"
                    onTextChanged: libraryScroll.selection = []
                    color: window.ink; placeholderTextColor: window.muted
                    font.pixelSize: 16; leftPadding: 12; rightPadding: 12
                    selectByMouse: true
                    Accessible.name: "搜索作品"
                    background: OutlinedSurface { radius: 8; outlineColor: librarySearch.activeFocus ? window.accent : window.borderColor }
                }
                ActionButton {
                    objectName: "libraryClearSearch"
                    visible: !!librarySearch.text; text: "清除"; quiet: true
                    onClicked: { librarySearch.clear(); librarySearch.focus = false; Qt.inputMethod.hide() }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                FormatSelect {
                    id: category; objectName: "libraryFilter"
                    Layout.fillWidth: true; Layout.preferredWidth: 1
                    model: ["全部作品", "我的收藏", "视频", "图文", "图片", "音频", "字幕", "重复文件", "回收站"]
                    onCurrentIndexChanged: libraryScroll.clearSelection()
                }
                FormatSelect {
                    id: sortBy
                    Layout.fillWidth: true; Layout.preferredWidth: 1
                    model: ["最新保存", "文件最大", "时长最长", "分辨率最高"]
                }
            }
            RowLayout {
                visible: libraryScroll.selecting; Layout.fillWidth: true; spacing: 4
                Label { text: "已选 " + libraryScroll.selection.length; color: window.muted; Layout.fillWidth: true }
                ActionButton {
                    text: libraryScroll.trash ? "还原" : "处理"
                    enabled: libraryScroll.selection.length > 0 && !downloadApp.storageBusy
                    onClicked: {
                        if (!libraryScroll.trash) tools.show(libraryScroll.selection)
                        else {
                            downloadApp.organize(libraryScroll.selection, "trashed", "false")
                            libraryScroll.clearSelection()
                        }
                    }
                }
                ActionButton {
                    text: "删除"; quiet: true
                    enabled: libraryScroll.selection.length > 0 && !downloadApp.storageBusy
                    onClicked: removeDialog.show(libraryScroll.selection)
                }
            }
            Label {
                visible: !!downloadApp.libraryStatus
                text: downloadApp.libraryStatus; color: window.muted; Layout.fillWidth: true; wrapMode: Text.Wrap
            }
            Label {
                objectName: "libraryEmptyState"
                visible: libraryScroll.resultCount === 0
                text: librarySearch.text.trim() ? "没有找到匹配作品" : libraryScroll.trash ? "回收站为空" :
                      category.currentIndex > 0 ? "没有匹配的作品" : "还没有保存的作品"
                color: window.muted; Layout.fillWidth: true
                Layout.topMargin: 36; horizontalAlignment: Text.AlignHCenter
            }
            Repeater {
                model: libraryScroll.filteredItems
                delegate: OutlinedSurface {
                    id: libraryCard
                    required property var modelData
                    Layout.fillWidth: true; implicitHeight: libraryBody.implicitHeight + 32
                    radius: 12
                    ColumnLayout {
                        id: libraryBody
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: 16; spacing: 12
                        RowLayout {
                            Layout.fillWidth: true
                            CheckBox {
                                visible: libraryScroll.selecting
                                Accessible.name: "选择作品"
                                checked: libraryScroll.selection.indexOf(libraryCard.modelData.id) >= 0
                                onToggled: libraryScroll.selection = window.toggle(libraryScroll.selection, libraryCard.modelData.id)
                            }
                            Label {
                                text: window.singleLine(libraryCard.modelData.title) || "作品"; textFormat: Text.PlainText
                                font.pixelSize: 16; font.weight: Font.DemiBold
                                wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight; Layout.fillWidth: true
                            }
                        }
                        Label {
                            readonly property var row: libraryCard.modelData
                            text: [row.pinned ? "置顶" : "", row.favorite ? "已收藏" : "", row.group, row.tags, row.author].filter(v => !!v).join(" · ")
                            visible: !!text; textFormat: Text.PlainText; color: window.accent; font.pixelSize: 14; Layout.fillWidth: true
                            elide: Text.ElideRight
                        }
                        Label { visible: !!libraryCard.modelData.details; text: libraryCard.modelData.details || ""; color: window.muted; font.pixelSize: 14; wrapMode: Text.Wrap; Layout.fillWidth: true }
                        RowLayout {
                            visible: !libraryScroll.selecting
                            Layout.fillWidth: true; spacing: 4
                            ActionButton { text: "查看"; Layout.fillWidth: true; Layout.preferredWidth: 1; onClicked: downloadApp.openLibraryItem(libraryCard.modelData.id) }
                            ActionButton { text: "分享"; Layout.fillWidth: true; Layout.preferredWidth: 1; onClicked: downloadApp.shareLibraryItem(libraryCard.modelData.id) }
                            ActionButton {
                                text: libraryScroll.trash ? "还原" : "更多"; quiet: true; Layout.fillWidth: true; Layout.preferredWidth: 1
                                objectName: "libraryTools_" + libraryCard.modelData.id
                                enabled: !downloadApp.storageBusy
                                onClicked: {
                                    const ids = [libraryCard.modelData.id]
                                    if (libraryScroll.trash) downloadApp.organize(ids, "trashed", "false")
                                    else tools.show(ids)
                                }
                            }
                            Button {
                                implicitWidth: 44; implicitHeight: 48; padding: 10
                                Accessible.name: "删除作品"
                                enabled: !downloadApp.storageBusy
                                onClicked: removeDialog.show([libraryCard.modelData.id])
                                contentItem: LineIcon { kind: "trash" }
                                background: Rectangle { color: parent.down ? window.disabledSurface : "transparent"; radius: 8 }
                            }
                        }
                    }
                }
            }
        }
    }
    Dialog {
        id: tools
        objectName: "workDialog"
        property var ids: []
        property var records: []
        readonly property var first: records[0] || ({})
        readonly property bool single: records.length === 1
        readonly property bool audio: single && first.kind === "audio"
        readonly property var operations: {
            if (!records.length) return []
            if (audio) return [["裁剪音频","trim"], ["格式转换","convert"]]
            if (single && first.kind === "video") return [
                ["裁剪视频","trim"], ["压缩视频","compress"], ["生成 GIF","gif"],
                ["截取画面","snapshot"], ["去除声音","mute"], ["格式转换","convert"], ["提取内嵌字幕","extract_subtitles"]
            ]
            const count = kind => records.filter(row => row.kind === kind).length
            if (count("video") === 1 && count("subtitle") === 1 && records.length === 2)
                return [["合成带字幕的视频","embed_subtitles"]]
            if (count("video") === records.length) return [["按选择顺序合并视频","merge"]]
            if (count("audio") <= 1 && count("image") + count("gallery") + count("audio") === records.length)
                return [["图片合成视频","slideshow"]]
            return []
        }
        readonly property string operation: (operations[toolChoice.currentIndex] || [])[1] || ""
        readonly property bool timed: ["trim","gif","snapshot"].indexOf(operation) !== -1
        function show(selection) {
            ids = selection.slice()
            records = ids.map(id => downloadApp.libraryItems.find(row => row.id === id)).filter(Boolean)
            if (!records.length) return
            groupName.text = single ? first.group || "" : ""
            tagText.text = single ? first.tags || "" : ""
            startAt.text = "0"; endAt.text = ""
            limit.text = "20"; slideDuration.text = "3"
            toolChoice.currentIndex = 0
            outputFormat.currentIndex = 0
            toolScroll.contentItem.contentY = 0
            open()
        }
        function save(field, value) {
            downloadApp.organize(ids, field, value)
            libraryScroll.clearSelection()
            close()
        }
        function run() {
            const spec = {op: operation, label: toolChoice.currentText}
            if (timed) {
                spec.start = startAt.text
                if (operation !== "snapshot") spec.end = endAt.text
            }
            if (operation === "compress") spec["target-mb"] = limit.text
            if (operation === "convert") spec.format = outputFormat.currentText
            if (operation === "slideshow") spec.seconds = slideDuration.text
            downloadApp.processLocal(ids, spec)
            libraryScroll.clearSelection()
            close()
        }
        modal: true; anchors.centerIn: Overlay.overlay
        width: Math.min(window.width - 32, 430)
        height: Math.max(160, Math.min(window.height - 92, toolBody.implicitHeight + 32))
        padding: 16; spacing: 0
        header: Item {}
        standardButtons: Dialog.NoButton
        background: OutlinedSurface { radius: 16 }
        contentItem: ScrollView {
            id: toolScroll
            clip: true; contentWidth: availableWidth
            ColumnLayout {
                id: toolBody
                width: toolScroll.availableWidth; spacing: 12
                RowLayout {
                    Layout.fillWidth: true
                    Label {
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        text: tools.single ? window.singleLine(tools.first.title) || "作品" : "已选 " + tools.ids.length + " 项"
                        Layout.minimumWidth: 0; maximumLineCount: 1; clip: true
                        textFormat: Text.PlainText; elide: Text.ElideRight; font.weight: Font.DemiBold
                    }
                    ActionButton { quiet: true; text: "关闭"; onClicked: tools.close() }
                }
                RowLayout {
                    Layout.fillWidth: true
                    ActionButton {
                        property bool saved: tools.records.every(row => row.favorite)
                        text: saved ? "取消收藏" : "收藏"; Layout.fillWidth: true
                        onClicked: tools.save("favorite", saved ? "false" : "true")
                    }
                    ActionButton {
                        property bool saved: tools.records.every(row => row.pinned)
                        text: saved ? "取消置顶" : "置顶"; Layout.fillWidth: true
                        onClicked: tools.save("pinned", saved ? "false" : "true")
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    EditField { id: groupName; maximumLength: 128; Layout.fillWidth: true; Layout.preferredWidth: 1; placeholderText: "分类" }
                    ActionButton { text: "设分类"; quiet: true; onClicked: tools.save("group",groupName.text) }
                }
                RowLayout {
                    Layout.fillWidth: true
                    EditField { id: tagText; maximumLength: 128; Layout.fillWidth: true; Layout.preferredWidth: 1; placeholderText: "标签" }
                    ActionButton { text: "设标签"; quiet: true; onClicked: tools.save("tags",tagText.text) }
                }
                RowLayout {
                    Layout.fillWidth: true; visible: tools.single
                    ActionButton {
                        visible: tools.first.kind === "video"
                        text: "导出 MP3"; Layout.fillWidth: true
                        enabled: !downloadApp.busy
                        onClicked: { downloadApp.extractLibraryAudio(tools.first.id); tools.close(); libraryScroll.clearSelection() }
                    }
                    ActionButton {
                        visible: !!tools.first.source_url
                        text: "重新选择素材"; Layout.fillWidth: true
                        onClicked: {
                            const source = tools.first.source_url
                            downloadApp.page = 0
                            downloadApp.link = source
                            downloadApp.options = ({})
                            window.showOptions = true; window.showTasks = false
                            tools.close(); libraryScroll.clearSelection()
                            if (!downloadApp.busy) downloadApp.inspect()
                        }
                    }
                }
                Label { visible: tools.operations.length > 0; text: "另存为新文件"; color: window.muted; font.pixelSize: 14 }
                FormatSelect {
                    id: toolChoice; objectName: "toolChoice"
                    visible: tools.operations.length > 0
                    Layout.fillWidth: true; model: tools.operations.map(pair => pair[0])
                }
                RowLayout {
                    visible: tools.timed; Layout.fillWidth: true
                    EditField {
                        id: startAt; Layout.fillWidth: true; Layout.preferredWidth: 1
                        placeholderText: "开始（秒）"; inputMethodHints: Qt.ImhFormattedNumbersOnly
                    }
                    EditField {
                        id: endAt; visible: tools.operation !== "snapshot"; Layout.fillWidth: true; Layout.preferredWidth: 1
                        placeholderText: "结束（秒）"; inputMethodHints: Qt.ImhFormattedNumbersOnly
                    }
                }
                RowLayout {
                    visible: tools.operation === "compress"; Layout.fillWidth: true
                    Label { text: "目标大小（MB）" }
                    EditField { id: limit; Layout.fillWidth: true; Layout.preferredWidth: 1; inputMethodHints: Qt.ImhFormattedNumbersOnly; placeholderText: "20" }
                }
                RowLayout {
                    visible: tools.operation === "slideshow"; Layout.fillWidth: true
                    Label { text: "每张图片（秒）" }
                    EditField { id: slideDuration; Layout.fillWidth: true; Layout.preferredWidth: 1; inputMethodHints: Qt.ImhFormattedNumbersOnly; placeholderText: "3" }
                }
                FormatSelect {
                    id: outputFormat
                    visible: tools.operation === "convert"
                    Layout.fillWidth: true
                    model: tools.audio ? ["mp3","flac","wav","m4a"] : ["mp4","mkv","mov","webm"]
                }
                ActionButton {
                    visible: tools.operations.length > 0
                    text: "开始处理"; primary: true; Layout.fillWidth: true
                    enabled: !!tools.operation && !downloadApp.busy
                    onClicked: tools.run()
                }
            }
        }
    }
    Dialog {
        id: removeDialog
        objectName: "removeDialog"
        property var ids: []
        property bool permanent: false
        function show(selection) {
            ids = selection.slice()
            permanent = libraryScroll.trash
            open()
        }
        title: permanent ? "彻底删除 " + ids.length + " 项？" : "移入回收站？"
        modal: true; anchors.centerIn: Overlay.overlay
        width: Math.min(window.width - 32, 320)
        padding: 20; spacing: 0
        standardButtons: Dialog.NoButton
        background: OutlinedSurface { radius: 16 }
        header: Label {
            text: removeDialog.title; color: window.ink
            leftPadding: 20; rightPadding: 20; topPadding: 20
            font.pixelSize: 20; font.weight: Font.DemiBold
            wrapMode: Text.Wrap
        }
        contentItem: Label {
            text: removeDialog.permanent ? "将删除所选作品的本地文件，无法撤销。" :
                  "所选作品会从作品库隐藏，文件仍保留在原位置，可从回收站还原。"; color: window.ink
            font.pixelSize: 16; wrapMode: Text.Wrap
        }
        footer: Item {
            implicitHeight: window.controlHeight + 20
            RowLayout {
                anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                anchors.leftMargin: 20; anchors.rightMargin: 20; anchors.bottomMargin: 20
                spacing: 12
                ActionButton {
                    objectName: "removeCancelButton"
                    text: "取消"; Layout.fillWidth: true; Layout.preferredWidth: 1
                    onClicked: removeDialog.reject()
                }
                ActionButton {
                    objectName: "removeConfirmButton"
                    text: removeDialog.permanent ? "删除" : "移入"; primary: true; Layout.fillWidth: true; Layout.preferredWidth: 1
                    onClicked: removeDialog.accept()
                }
            }
        }
        onAccepted: {
            libraryScroll.clearSelection()
            if (permanent) ids.forEach(id => downloadApp.removeLibraryItem(id))
            else downloadApp.organize(ids, "trashed", "true")
        }
    }
    ScrollView {
        id: settingsScroll
        objectName: "settingsScroll"
        visible: downloadApp.page === 2
        anchors.fill: parent; anchors.topMargin: appHeader.height; anchors.bottomMargin: appFooter.height; contentWidth: availableWidth
        leftPadding: window.inset + Math.max(SafeArea.margins.left, window.previewSafeLeft); rightPadding: window.inset + Math.max(SafeArea.margins.right, window.previewSafeRight); topPadding: 24; bottomPadding: 32
        clip: true
        ColumnLayout {
            width: settingsScroll.availableWidth; spacing: 24
            Label { text: "设置"; font.pixelSize: window.pageTitleSize; font.weight: Font.DemiBold }
            OutlinedSurface {
                Layout.fillWidth: true; implicitHeight: formatBody.implicitHeight + 32
                radius: 12
                ColumnLayout {
                    id: formatBody
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.margins: 16; spacing: 16
                    Label { text: "导出格式"; font.pixelSize: 18; font.weight: Font.DemiBold }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 8
                        Label { text: "视频"; Layout.preferredWidth: 64 }
                        FormatSelect {
                            Layout.fillWidth: true; model: ["MP4（默认）", "MKV", "MOV", "WebM"]
                            currentIndex: ["mp4", "mkv", "mov", "webm"].indexOf(downloadApp.videoFormat)
                            onActivated: downloadApp.videoFormat = ["mp4", "mkv", "mov", "webm"][currentIndex]
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 8
                        Label { text: "图片"; Layout.preferredWidth: 64 }
                        FormatSelect {
                            Layout.fillWidth: true; model: ["PNG（默认）", "JPEG", "WebP", "原始格式"]
                            currentIndex: ["png", "jpg", "webp", "original"].indexOf(downloadApp.imageFormat)
                            onActivated: downloadApp.imageFormat = ["png", "jpg", "webp", "original"][currentIndex]
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 8
                        Label { text: "MP3"; Layout.preferredWidth: 64 }
                        FormatSelect {
                            Layout.fillWidth: true; model: ["128 kbps", "192 kbps", "256 kbps", "320 kbps"]
                            currentIndex: [128, 192, 256, 320].indexOf(downloadApp.audioBitrate)
                            onActivated: downloadApp.audioBitrate = [128, 192, 256, 320][currentIndex]
                        }
                    }
                }
            }
            ColumnLayout {
                objectName: "updateSection"
                Layout.fillWidth: true; spacing: 12
                Label { text: "软件更新"; font.pixelSize: 18; font.weight: Font.DemiBold }
                CheckBox {
                    text: "启动时检查更新"; checked: downloadApp.autoUpdate
                    onToggled: downloadApp.autoUpdate = checked
                    palette.windowText: window.ink
                }
                Label {
                    objectName: "updateStatusLabel"
                    visible: !!downloadApp.updateStatus
                    text: downloadApp.updateStatus; color: window.muted
                    wrapMode: Text.Wrap; Layout.fillWidth: true
                }
                ProgressLine {
                    objectName: "updateProgressBar"
                    Layout.fillWidth: true
                    visible: downloadApp.updateBusy
                    value: Math.max(0, downloadApp.updateProgress)
                    indeterminate: downloadApp.updateProgress < 0 || downloadApp.updateState === "verifying"
                    Accessible.name: "更新下载进度"
                }
                Label {
                    objectName: "updateDetailsLabel"
                    visible: !!downloadApp.updateDetails
                    text: downloadApp.updateDetails; color: window.muted
                    font.pixelSize: window.metadataTextSize; wrapMode: Text.Wrap; Layout.fillWidth: true
                }
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    ActionButton {
                        objectName: "updatePrimaryButton"
                        Layout.fillWidth: true
                        visible: !downloadApp.updateBusy
                        enabled: !downloadApp.updateChecking
                        primary: downloadApp.updateAvailable || downloadApp.updateCanInstall
                        text: downloadApp.updateChecking ? "正在检查…"
                              : downloadApp.updateCanInstall ? (downloadApp.updateState === "permission" ? "允许安装" : "立即安装")
                              : downloadApp.updateAvailable ? (downloadApp.updateState === "error" || downloadApp.updateState === "cancelled" ? "重新下载" : "下载更新")
                              : "检查更新"
                        onClicked: downloadApp.updateCanInstall ? downloadApp.installUpdate()
                                   : downloadApp.updateAvailable ? downloadApp.openUpdate() : downloadApp.checkForUpdates(true)
                    }
                    ActionButton {
                        objectName: "updateCancelButton"
                        Layout.fillWidth: true; visible: downloadApp.updateBusy
                        text: "取消下载"; onClicked: downloadApp.cancelUpdate()
                    }
                    ActionButton {
                        objectName: "updateCheckButton"
                        visible: downloadApp.updateAvailable && !downloadApp.updateBusy && !downloadApp.updateCanInstall
                        enabled: !downloadApp.updateChecking
                        text: "检查更新"; quiet: true; onClicked: downloadApp.checkForUpdates(true)
                    }
                }
                Label { text: "当前版本 " + downloadApp.version; color: window.muted; font.pixelSize: window.metadataTextSize }
            }
            ColumnLayout {
                Layout.fillWidth: true; spacing: 8
                Label { text: "保存位置"; font.pixelSize: 18; font.weight: Font.DemiBold }
                Label { text: downloadApp.saveLocation; color: window.muted; font.pixelSize: 14; wrapMode: Text.Wrap; Layout.fillWidth: true }
                Label { visible: !!downloadApp.libraryStatus; text: downloadApp.libraryStatus; color: window.muted; wrapMode: Text.Wrap; Layout.fillWidth: true }
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    ActionButton { text: "更改位置"; Layout.fillWidth: true; enabled: !downloadApp.busy && !downloadApp.storageBusy; onClicked: downloadApp.chooseSaveLocation() }
                    ActionButton { text: "默认位置"; quiet: true; enabled: !downloadApp.busy && !downloadApp.storageBusy; onClicked: downloadApp.resetSaveLocation() }
                }
                ActionButton {
                    visible: downloadApp.storageBusy
                    text: "重试清理"; quiet: true
                    onClicked: downloadApp.refreshLibrary()
                }
            }
            DisclosureGroup {
                title: "运行日志"
            }
        }
    }
    component DisclosureGroup: ColumnLayout {
        property string title
        Layout.fillWidth: true; spacing: 8
        CheckBox { id: logsToggle; text: parent.title; palette.windowText: window.muted }
        TextArea {
            visible: logsToggle.checked
            Layout.fillWidth: true; Layout.preferredHeight: 180
            text: downloadApp.logs; readOnly: true; wrapMode: TextEdit.Wrap
            color: window.muted; font.pixelSize: 13
            background: OutlinedSurface { radius: 8 }
        }
    }
}

