#include "Controller.h"
#include <QClipboard>
#include <QGuiApplication>
#include <QJsonDocument>
#include <QJsonArray>
#include <QRegularExpression>
#include <QTimer>
#include <QUrl>
#include <QUrlQuery>
#include <QSettings>
#include <QList>
#include <QStringList>
#include <QUuid>
#include <QSet>
#include <QCryptographicHash>
#include <algorithm>
#ifdef Q_OS_ANDROID
#include <QJniObject>
#endif

static constexpr auto bridge = "com/localvideodownloader/app/DownloadBridge";
static QString clockText(double seconds) {
    int s = qRound(seconds);
    return QString("%1:%2").arg(s / 60, 2, 10, QChar('0')).arg(s % 60, 2, 10, QChar('0'));
}
static QSettings settings() {
#ifdef VD_QUEUE_TEST
    return QSettings(qEnvironmentVariable("VD_QUEUE_FILE"), QSettings::IniFormat);
#else
    return QSettings("LocalVideoDownloader", "VideoDownloader");
#endif
}

Controller::Controller(QObject *parent) : QObject(parent) {
#if defined(Q_OS_ANDROID) || defined(VD_QUEUE_TEST)
    restoreQueue();
#endif
#ifdef Q_OS_ANDROID
    auto timer = new QTimer(this);
    connect(timer, &QTimer::timeout, this, [this] {
        const auto text = QJniObject::callStaticObjectMethod(bridge, "takeSharedText", "()Ljava/lang/String;").toString();
        if (!text.isEmpty()) { setPage(0); setLink(text); }
        const auto events = QJniObject::callStaticObjectMethod(bridge, "takeEvents", "()Ljava/lang/String;").toString();
        for (const auto &line : events.split('\n', Qt::SkipEmptyParts)) consume(line);
        startNext();
    });
    timer->start(150);
    QJniObject::callStaticMethod<void>(bridge, "refreshUpdate", "()V");
    QTimer::singleShot(300, this, &Controller::refreshLibrary);
    if (autoUpdate()) QTimer::singleShot(2500, this, [this] { checkForUpdates(false); });
#endif
}
void Controller::setPage(int value) {
    if (value < 0 || value > 3 || m_page == value) return;
    m_page = value; if(value==3)refreshLibrary(); emit changed(); emit tasksChanged();
}
QString Controller::version() const { return QStringLiteral(APP_VERSION); }
bool Controller::autoUpdate() const { return settings().value("autoUpdate", true).toBool(); }
void Controller::setAutoUpdate(bool enabled) { settings().setValue("autoUpdate", enabled); emit changed(); }
QString Controller::videoFormat() const {
    const auto value = settings().value("videoFormat", "mp4").toString();
    return QStringList{"mp4", "mkv", "mov", "webm"}.contains(value) ? value : "mp4";
}
QString Controller::imageFormat() const {
    const auto value = settings().value("imageFormat", "png").toString();
    return QStringList{"png", "jpg", "webp", "original"}.contains(value) ? value : "png";
}
int Controller::audioBitrate() const {
    const auto value = settings().value("audioBitrate", 192).toInt();
    return QList<int>{128, 192, 256, 320}.contains(value) ? value : 192;
}
void Controller::setVideoFormat(const QString &value) {
    if (QStringList{"mp4", "mkv", "mov", "webm"}.contains(value)) { settings().setValue("videoFormat", value); emit changed(); }
}
void Controller::setImageFormat(const QString &value) {
    if (QStringList{"png", "jpg", "webp", "original"}.contains(value)) { settings().setValue("imageFormat", value); emit changed(); }
}
void Controller::setAudioBitrate(int value) {
    if (QList<int>{128, 192, 256, 320}.contains(value)) { settings().setValue("audioBitrate", value); emit changed(); }
}
bool Controller::canExtractLast() const {
    return !m_video.result.isEmpty() && (m_video.result["kind"] == "video"
            || m_video.result["content_type"] == "video" || m_video.result["mime"].toString().startsWith("video/"));
}
void Controller::checkForUpdates(bool manual) {
    if (updateBusy() || m_updateChecking || m_updateCanInstall) return;
    m_updateChecking = true;
    if (manual) m_updateStatus = "正在检查更新…";
    emit changed();
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(bridge, "checkForUpdates", "(Z)V", manual);
#else
    m_updateChecking = false;
    m_updateStatus = "请在手机上检查更新。";
    emit changed();
#endif
}
void Controller::openUpdate() {
    if (!m_updateAvailable || updateBusy() || m_updateChecking) return;
    m_updateState = "downloading"; m_updateProgress = -1; m_updateCanInstall = false;
    m_updateStatus = "准备下载更新…"; m_updateDetails.clear();
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(bridge, "startUpdate", "()V");
#else
    m_updateState = "error"; m_updateStatus = "请在手机上下载更新。";
#endif
    emit changed();
}
void Controller::cancelUpdate() {
    if (!updateBusy()) return;
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(bridge, "cancelUpdate", "()V");
#endif
}
void Controller::installUpdate() {
    if (!m_updateCanInstall || updateBusy() || m_updateChecking) return;
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(bridge, "installUpdate", "()V");
#endif
}
static QString supportedPlatform(const QUrl &url) {
    if (!url.isValid() || !url.userInfo().isEmpty() || url.port() != -1
            || (url.scheme() != "https" && url.scheme() != "http") || url.authority() != url.host()) return {};
    const auto host = url.host().toLower();
    auto path = url.path();
    while (path.endsWith('/')) path.chop(1);
    auto matches = [&path](const QString &pattern) { return QRegularExpression(pattern).match(path).hasMatch(); };
    if (host == "b23.tv") return matches("^/[A-Za-z0-9_-]{3,}$") ? "Bilibili" : QString();
    if (QStringList{"bilibili.com", "www.bilibili.com", "m.bilibili.com"}.contains(host))
        return matches("^/(?:video/(?:BV[0-9A-Za-z]+|av[0-9]+)|bangumi/play/ep[0-9]+)$") ? "Bilibili" : QString();
    if (host == "v.douyin.com") return matches("^/[A-Za-z0-9_-]{3,}$") ? "抖音" : QString();
    if (QStringList{"douyin.com", "www.douyin.com", "m.douyin.com", "iesdouyin.com", "www.iesdouyin.com"}.contains(host)) {
        const QUrlQuery query(url);
        const auto selected = query.queryItemValue("modal_id").isEmpty() ? query.queryItemValue("vid") : query.queryItemValue("modal_id");
        return matches("^/(?:share/)?(?:video|note|slides)/[0-9]+$") || QRegularExpression("^[0-9]+$").match(selected).hasMatch() ? "抖音" : QString();
    }
    if (host == "t.co") return matches("^/[A-Za-z0-9_-]{3,}$") ? "X" : QString();
    if (QStringList{"x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com", "m.twitter.com"}.contains(host))
        return matches("^/[^/]+/status/[0-9]+(?:/video/[0-9]+)?$") ? "X" : QString();
    if (QStringList{"instagram.com", "www.instagram.com", "m.instagram.com"}.contains(host))
        return matches("^/(?:reel|reels|p|tv)/[A-Za-z0-9_-]+$") ? "Instagram" : QString();
    if (host == "youtu.be") return matches("^/[A-Za-z0-9_-]{11}$") ? "YouTube" : QString();
    if (host == "xhslink.com" || host == "www.xhslink.com")
        return matches("^/(?:[A-Za-z]/)?[A-Za-z0-9_-]{3,}$") ? "小红书" : QString();
    if (host == "www.xiaohongshu.com" || host == "xiaohongshu.com")
        return matches("^/(?:explore|discovery/item)/[A-Fa-f0-9]{24}$") ? "小红书" : QString();
    if (host == "vm.tiktok.com" || host == "vt.tiktok.com")
        return matches("^/[A-Za-z0-9_-]{3,}$") ? "TikTok" : QString();
    if (host == "www.tiktok.com" || host == "tiktok.com")
        return matches("^/(?:t/[A-Za-z0-9_-]{3,}|(?:(?:@[\\w.-]+|share)/video|embed)/[0-9]+)$") ? "TikTok" : QString();
    if (host == "m.weibo.cn") return matches("^/(?:status|detail)/[a-zA-Z0-9]+$") ? "微博" : QString();
    if (host == "weibo.com" || host == "www.weibo.com")
        return matches("^/(?:[0-9]+/[A-Za-z0-9]+|tv/show/[0-9]+:(?:[0-9a-f]{32}|[0-9]{16,}))$") ? "微博" : QString();
    if (host == "video.weibo.com" && path == "/show")
        return QRegularExpression("^[0-9]+:(?:[0-9a-f]{32}|[0-9]{16,})$").match(QUrlQuery(url).queryItemValue("fid")).hasMatch() ? "微博" : QString();
    if (QStringList{"ixigua.com","www.ixigua.com","m.ixigua.com"}.contains(host))
        return matches("^/(?:video/)?[0-9]{6,}$") ? "西瓜视频" : QString();
    if (host == "pin.it") return matches("^/[A-Za-z0-9_-]{3,}$") ? "Pinterest" : QString();
    if (host == "www.pinterest.com" || host == "pinterest.com")
        return matches("^/pin/(?:[\\w-]+--)?[0-9]+$") ? "Pinterest" : QString();
    if (QStringList{"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}.contains(host)) {
        const auto ids = QUrlQuery(url).allQueryItemValues("v");
        const auto lists = QUrlQuery(url).allQueryItemValues("list");
        if (path == "/playlist" && ids.isEmpty() && lists.size() == 1 &&
                QRegularExpression("^[A-Za-z0-9_-]{3,128}$").match(lists.first()).hasMatch()) return "YouTube";
        return (path == "/watch" && ids.size() == 1 && QRegularExpression("^[A-Za-z0-9_-]{11}$").match(ids.first()).hasMatch())
            || matches("^/(?:shorts|embed|live)/[A-Za-z0-9_-]{11}$") ? "YouTube" : QString();
    }
    return {};
}
static QString normalizedShareText(QString text) {
    // Rendered share messages can escape only the scheme's colon.
    text.replace(QRegularExpression(QStringLiteral(R"(\b(https?)\\(?=://))"),
                                    QRegularExpression::CaseInsensitiveOption), QStringLiteral("\\1"));
    return text;
}
static QStringList workLinks(const QString &text) {
    QStringList links;
    static const QRegularExpression urls("https?://(?:(?!https?://)[^\\s<>\"“”。；！？，、【】（）])+",
                                         QRegularExpression::CaseInsensitiveOption);
    const auto clean = normalizedShareText(text);
    auto matches = urls.globalMatch(clean);
    while (matches.hasNext()) {
        auto candidate = matches.next().captured();
        while (!candidate.isEmpty() && QString(",）)]};;、。").contains(candidate.back())) candidate.chop(1);
        const QUrl url(candidate);
        if (candidate.size() <= 4096 && !supportedPlatform(url).isEmpty()) links << candidate;
    }
    return links;
}
void Controller::setLink(const QString &text) {
    auto &state = current();
    if (state.link == text) return;
    state.link = text;
    state.platform = supportedPlatform(QUrl(workLinks(text).value(0)));
    state.preview.clear();
    state.options.remove("indices");
    if (!taskBusy()) { state.failed = false; state.loginRequired = false; }
    emit changed();
}
void Controller::setOptions(const QVariantMap &options) {
    auto &profile = current().options;
    profile = options;
    const auto asset = profile.value("asset", "all").toString();
    if (asset != "all" && asset != "video") {
        profile.remove("quality"); profile.remove("fps"); profile.remove("subtitle");
    }
    if (!profile.contains("subtitle")) profile.remove("lang");
    if (asset != "all" && asset != "images" && asset != "live") profile.remove("indices");
    emit changed();
}
bool Controller::mayLogin() const {
    return !platform().isEmpty() && (!current().failed || current().loginRequired);
}
void Controller::paste() { setLink(QGuiApplication::clipboard()->text()); }
static QString queueIdentity(const QString &text) {
    QRegularExpression links("https?://[^\\s<>\"“”。；！？]+", QRegularExpression::CaseInsensitiveOption);
    const auto clean = normalizedShareText(text);
    auto matches = links.globalMatch(clean);
    while (matches.hasNext()) {
        auto candidate = matches.next().captured();
        while (!candidate.isEmpty() && QString(",）)]};;、。").contains(candidate.back())) candidate.chop(1);
        QUrl url(candidate);
        const QString site = supportedPlatform(url);
        if (site.isEmpty()) continue;
        QString path = url.path();
        while (path.endsWith('/')) path.chop(1);
        QUrlQuery query(url), selected;
        QString host = url.host().toLower();
        if (site == "YouTube") {
            const QString id = path == "/watch" ? query.queryItemValue("v") : path.section('/', -1);
            return "youtube:" + id;
        }
        if (site == "Instagram") return "instagram:" + path.section('/', -1);
        if (site == "小红书" && host.endsWith("xiaohongshu.com")) return "xiaohongshu:" + path.section('/', -1).toLower();
        if (site == "TikTok" && !path.startsWith("/t/") && path.count('/') >= 2) return "tiktok:" + path.section('/', -1);
        if (site == "西瓜视频") return "ixigua:" + path.section('/', -1);
        if (site == "Pinterest" && host != "pin.it") return "pinterest:" + path.section("--", -1).section('/', -1);
        if (host == "video.weibo.com") return "weibo:" + query.queryItemValue("fid");
        if (site == "微博" && path.startsWith("/tv/show/")) return "weibo:" + path.section('/', -1);
        if (site == "抖音") {
            if (host != "v.douyin.com" && QRegularExpression("/(?:note|video|slides)/[0-9]+$").match(path).hasMatch())
                return "douyin:" + path.section('/', -1);
            QString id = query.queryItemValue("modal_id");
            if (id.isEmpty()) id = query.queryItemValue("vid");
            if (!id.isEmpty()) return "douyin:" + id;
            if (host != "v.douyin.com") return "douyin:" + path.section('/', -1);
        }
        if (site == "Bilibili") {
            if (host != "b23.tv") host = "www.bilibili.com";
            const auto part = query.queryItemValue("p");
            if (QRegularExpression("^[0-9]+$").match(part).hasMatch()) selected.addQueryItem("p", part);
        }
        if (site == "X" && host != "t.co") host = "x.com";
        url.setScheme("https"); url.setHost(host); url.setPath(path); url.setQuery(selected); url.setFragment({});
        return url.toString();
    }
    return text.trimmed();
}
static QString savedLink(const QString &link) {
    // Persist only supported routing identifiers. Never persist share tokens.
    QUrl url(link);
    QUrlQuery source(url), kept;
    for (const QString &key : {"v", "p", "fid", "modal_id", "vid"}) {
        QString value = source.queryItemValue(key);
        if (!value.isEmpty() && value.size() <= 64) kept.addQueryItem(key, value);
    }
    url.setQuery(kept);
    url.setFragment({});
    return url.toString();
}

QString Controller::PendingDownload::identity(const QString &url) const {
    auto profile = options;
    profile.remove("force");
    if (profile.contains("indices")) {
        auto selection = profile.value("indices").toString().split(',', Qt::SkipEmptyParts);
        selection.sort();
        profile["indices"] = selection.join(',');
    }
    const auto bytes = QJsonDocument(QJsonObject::fromVariantMap(profile)).toJson(QJsonDocument::Compact);
    const auto format = mode == "audio" ? QString::number(audioBitrate) :
        videoFormat + "|" + imageFormat + "|" + QString::number(audioBitrate);
    return queueIdentity(url) + "|" + mode + "|" + format + "|"
            + QCryptographicHash::hash(bytes, QCryptographicHash::Sha256).toHex();
}

QJsonObject Controller::PendingDownload::toJson() const {
    return {{"link", savedLink(link)}, {"mode", mode}, {"video", videoFormat}, {"image", imageFormat},
            {"bitrate", audioBitrate}, {"options", QJsonObject::fromVariantMap(options)},
            {"failed", !failure.isEmpty()}, {"token", token}};
}

void Controller::checkpoint() {
    QJsonArray rows;
    if (!m_active.key.isEmpty() && !m_active.inspect) {
        auto active = m_active.toJson();
        active["running"] = true;
        rows.append(active);
    }
    for (const auto &task : m_queue) rows.append(task.toJson());
    auto prefs = settings();
    if (rows.isEmpty()) prefs.remove("pendingV2");
    else prefs.setValue("pendingV2", QJsonDocument(rows).toJson(QJsonDocument::Compact));
    prefs.sync();
    if (prefs.status() != QSettings::NoError) currentQueueStatus() = "未能保存任务列表，请检查可用空间。";
    emit tasksChanged();
    emit changed();
}

void Controller::restoreQueue() {
    const auto rows = QJsonDocument::fromJson(settings().value("pendingV2").toByteArray()).array();
    QSet<QString> seen;
    for (const auto &value : rows) {
        const auto row = value.toObject();
        PendingDownload task;
        task.link = row["link"].toString();
        task.mode = row["mode"].toString();
        task.platform = supportedPlatform(QUrl(task.link));
        if (task.platform.isEmpty() || (task.mode != "video" && task.mode != "audio")) continue;
        task.videoFormat = row["video"].toString();
        task.imageFormat = row["image"].toString();
        task.audioBitrate = row["bitrate"].toInt(192);
        task.options = row["options"].toObject().toVariantMap();
        task.token = row["token"].toString();
        if (task.token.isEmpty()) continue;
        task.key = task.identity(task.link);
        if (seen.contains(task.key)) continue;
        seen.insert(task.key);
        if (row["running"].toBool() && nativeWorkerRunning()) {
            m_active = task; m_busy = true; m_activeMode = task.mode; m_activeKey = task.key;
            auto &state = forMode(task.mode);
            state.hasTask = true; state.status = "正在处理任务…"; state.title = task.platform;
        } else {
            if (row["failed"].toBool()) task.failure = "上次下载失败";
            m_queue.enqueue(task);
        }
        if (seen.size() >= 65) break;
    }
    // Preserve the user's network/data choice when the OS killed the process.
    m_paused = !m_busy && std::any_of(m_queue.cbegin(),m_queue.cend(),[](const auto &task){return task.failure.isEmpty();});
    if (m_paused) {
        for (const auto &task : m_queue)
            (task.mode == "audio" ? m_audioQueueStatus : m_videoQueueStatus) = "已恢复上次的任务，可继续下载。";
    }
}

int Controller::queuedCount() const {
    int count = 0;
    for (const auto &task : m_queue) if (task.mode == currentMode()) ++count;
    return count;
}
QVariantList Controller::tasks() const {
    QVariantList result;
    for (const auto &task : m_queue) {
        if (task.mode != currentMode()) continue;
        result.append(QVariantMap{{"title", task.platform + " · " + savedLink(task.link)},
                                  {"id", task.token}, {"error", task.failure}});
    }
    return result;
}
void Controller::clearQueue() {
    const auto mode = currentMode();
    for (int i = m_queue.size() - 1; i >= 0; --i) if (m_queue.at(i).mode == mode) m_queue.removeAt(i);
    if (m_queue.isEmpty() && !m_pausing) m_paused = false;
    currentQueueStatus().clear();
    checkpoint();
}
void Controller::editQueue(const QString &id, const QString &action) {
    for (int i = 0; i < m_queue.size(); i++) {
        if (m_queue.at(i).token != id || m_queue.at(i).mode != currentMode()) continue;
        if (action == "remove") m_queue.removeAt(i);
        else if (action == "first") m_queue.move(i, 0);
        else if (action == "retry") {
            m_queue[i].failure.clear();
            m_queue.move(i, 0);
            m_paused = false;
        } else if (action == "last") m_queue.move(i, m_queue.size() - 1);
        if (m_queue.isEmpty() && !m_pausing) m_paused = false;
        currentQueueStatus().clear();
        checkpoint();
        startNext();
        return;
    }
}
void Controller::pauseQueue(bool pause) {
    if (m_pausing) return;
    m_paused = pause;
    if (pause && canPause()) {
        m_pausing = true;
        cancel();
        current().status = "正在暂停…";
    }
    if (!pause) { m_audioQueueStatus.clear(); m_videoQueueStatus.clear(); }
    checkpoint();
    startNext();
}
bool Controller::nativeWorkerRunning() const {
#ifdef Q_OS_ANDROID
    return QJniObject::callStaticMethod<jboolean>("com/localvideodownloader/app/DownloadService", "isRunning", "()Z");
#else
    return false;
#endif
}
void Controller::startNext() {
    if (m_paused || m_busy || m_pickerPending || m_storageBusy || m_queue.isEmpty() || nativeWorkerRunning()) return;
    for (int i = 0; i < m_queue.size(); ++i) {
        if (m_queue.at(i).failure.isEmpty()) {
            const auto task = m_queue.takeAt(i);
            startPending(task);
            return;
        }
    }
}
void Controller::inspect() {
    const auto links = workLinks(link());
    if (busy() || nativeWorkerRunning() || links.size() != 1) {
        currentQueueStatus() = "请在任务空闲时预览一条作品链接。";
        emit changed(); return;
    }
    PendingDownload task{links[0], platform(), currentMode(), videoFormat(), imageFormat(), {}, audioBitrate()};
    task.inspect = true; task.key = task.identity(task.link);
    startPending(task);
}
void Controller::start() {
    if (m_pickerPending || m_storageBusy) return;
    auto &state = current();
    const auto links = workLinks(state.link);
    if (links.isEmpty()) {
        currentQueueStatus() = "未识别到支持的作品链接。";
        emit changed(); return;
    }
    for (const auto &link : links) {
        const auto url = QUrl(link);
        if (supportedPlatform(url) == "YouTube" && url.path().startsWith("/playlist")) {
            currentQueueStatus() = "请单独预览播放列表，勾选要下载的分集。";
            emit changed(); return;
        }
    }
    int duplicate = 0, added = 0, overflow = 0;
    for (const auto &link : links) {
        PendingDownload task{link, supportedPlatform(QUrl(link)), currentMode(), videoFormat(), imageFormat(), {}, audioBitrate()};
        task.options = state.options;
        task.token = QUuid::createUuid().toString(QUuid::WithoutBraces);
        task.key = task.identity(link);
        if (m_active.key == task.key && !m_active.inspect) { ++duplicate; continue; }
        const auto existing = std::find_if(m_queue.begin(), m_queue.end(), [&task](const auto &pending) { return pending.key == task.key; });
        if (existing != m_queue.end()) {
            if (!existing->failure.isEmpty()) { *existing = task; ++added; }
            else ++duplicate;
            continue;
        }
        if (m_queue.size() >= 64) { ++overflow; continue; }
        ++added;
        m_queue.enqueue(task);
    }
    state.options.remove("force");
    QStringList summary;
    if (links.size() > 1) summary << QString("添加 %1 项").arg(added);
    if (duplicate) summary << QString("重复 %1 项").arg(duplicate);
    if (overflow) summary << QString("队列已满，另有 %1 项未添加").arg(overflow);
    currentQueueStatus() = summary.join(" · ");
    checkpoint();
    startNext();
}

void Controller::startPending(const PendingDownload &task) {
    auto &state = forMode(task.mode);
    m_active = task;
    m_busy = true; m_activeMode = task.mode; m_activeKey = task.key;
    state.progress = -1; state.result = {}; state.logs.clear(); state.hasTask = true;
    state.failed = false; state.loginRequired = false;
    state.title = task.inspect ? "正在预览" : "正在读取作品信息";
    state.status = "正在连接 " + task.platform + "…";
    state.details.clear();
    checkpoint();
#ifdef Q_OS_ANDROID
    QJsonObject options = QJsonObject::fromVariantMap(task.options);
    options["inspect"] = task.inspect;
    options["profile"] = task.key.section('|', 1);
    QJniObject::callStaticMethod<void>(bridge, "start", "(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;ILjava/lang/String;)V",
        QJniObject::fromString(task.link).object<jstring>(), QJniObject::fromString(task.mode).object<jstring>(),
        QJniObject::fromString(task.videoFormat).object<jstring>(), QJniObject::fromString(task.imageFormat).object<jstring>(), task.audioBitrate,
        QJniObject::fromString(QString::fromUtf8(QJsonDocument(options).toJson(QJsonDocument::Compact))).object<jstring>());
#else
    consume(R"({"event":"error","message":"请在安卓设备上运行。"})");
#endif
    emit changed();
}

void Controller::finishPending(const QString &event, const QJsonObject &data) {
    if (m_active.key.isEmpty()) return;
    if (!m_active.inspect) {
        if ((event == "cancelled" || event == "error") && m_pausing) {
            m_queue.prepend(m_active);
            auto &state = forMode(m_active.mode);
            state.status = "已暂停，继续时将复用可用的下载缓存。";
            state.title = m_active.platform;
            state.details.clear();
        } else if (event == "error") {
            m_active.failure = forMode(m_active.mode).status.left(240);
            m_queue.append(m_active);
        } else if (event == "complete") {
            const auto url = data["source_url"].toString();
            if (!supportedPlatform(QUrl(url)).isEmpty()) {
                const auto key = m_active.identity(url);
                for (int i = m_queue.size() - 1; i >= 0; --i)
                    if (m_queue.at(i).key == key) m_queue.removeAt(i);
            }
        }
    }
    m_active = {};
    m_activeKey.clear();
    m_pausing = false;
    if (m_queue.isEmpty()) m_paused = false;
    checkpoint();
}

void Controller::chooseLocalVideo() {
    if (busy()) return;
    setPage(1);
#ifdef Q_OS_ANDROID
    m_pickerPending = true;
    QJniObject::callStaticMethod<void>(bridge, "pickVideo", "(ILjava/lang/String;)V", audioBitrate(),
        QJniObject::fromString(m_audio.options.value("audioFormat", "mp3").toString()).object<jstring>());
#else
    m_audio.hasTask = true; m_audio.title = "选择本地视频"; m_audio.status = "请在安卓设备上选择视频。";
#endif
    emit changed();
}
void Controller::extractLastAudio() {
    if (busy() || !canExtractLast()) return;
    setPage(1);
    m_audio.options.remove("audioFormat");
#ifdef Q_OS_ANDROID
    m_pickerPending = true;
    QJniObject::callStaticMethod<void>(bridge, "extractLastAudio", "(I)V", audioBitrate());
#else
    m_audio.hasTask = true; m_audio.title = "提取 MP3"; m_audio.status = "请在安卓设备上运行。";
#endif
    emit changed();
}
void Controller::cancel() {
    if (!taskBusy()) return;
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(bridge, "cancel", "()V");
#endif
    auto &state = current(); state.status = "正在取消…";
#ifndef Q_OS_ANDROID
    m_busy = false; state.progress = 0; state.status = "已取消，可重试。";
#endif
    emit changed();
}
void Controller::login() {
#ifdef Q_OS_ANDROID
    const auto platform = current().platform;
    QString key = platform == "Bilibili" ? "bilibili" : platform == "抖音" ? "douyin" :
                  platform == "Instagram" ? "instagram" : platform == "YouTube" ? "youtube" :
                  platform == "小红书" ? "xiaohongshu" : platform == "微博" ? "weibo" :
                  platform == "西瓜视频" ? "ixigua" : platform.toLower();
    QJniObject::callStaticMethod<void>(bridge, "login", "(Ljava/lang/String;)V", QJniObject::fromString(key).object<jstring>());
#endif
}
void Controller::openResult() {
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(bridge, "openResultForMode", "(Ljava/lang/String;Z)V",
                                    QJniObject::fromString(currentMode()).object<jstring>(), false);
#endif
}
void Controller::shareResult() {
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(bridge, "openResultForMode", "(Ljava/lang/String;Z)V",
                                    QJniObject::fromString(currentMode()).object<jstring>(), true);
#endif
}
void Controller::consume(const QString &line) {
    const auto data = QJsonDocument::fromJson(line.toUtf8()).object();
    if (data.isEmpty()) return;
    const auto event = data["event"].toString();
    if(event=="library") {
        m_library=data["items"].toArray().toVariantList();m_saveLocation=data["save_location"].toString(m_saveLocation);m_storageBusy=data["storage_busy"].toBool();emit changed();return;
    }
    if(event=="storage") {m_libraryStatus=data["message"].toString();m_storageBusy=data["busy"].toBool();m_saveLocation=data["save_location"].toString(m_saveLocation);emit changed();return;}
    if(event=="library_error") {m_libraryStatus=data["message"].toString();emit changed();return;}
    if (event == "update_transfer") {
        m_updateState = data["state"].toString("idle");
        m_updateProgress = qBound(-1.0, data["progress"].toDouble(-1), 1.0);
        m_updateCanInstall = data["canInstall"].toBool();
        if (data.contains("version")) m_updateVersion = data["version"].toString();
        m_updateStatus = data["message"].toString();
        m_updateDetails = data["details"].toString();
        const double downloaded = data["downloaded"].toDouble();
        const double total = data["total"].toDouble();
        if (m_updateDetails.isEmpty() && total > 0 && m_updateState != "idle") {
            m_updateDetails = QString("%1 / %2 MB").arg(downloaded / 1048576, 0, 'f', 1).arg(total / 1048576, 0, 'f', 1);
            if (m_updateProgress >= 0) m_updateDetails += QString(" · %1%").arg(qRound(m_updateProgress * 100));
        }
        if (m_updateState != "idle") m_updateAvailable = true;
        emit changed(); return;
    }
    if (event == "update") {
        m_updateChecking = false;
        if (data.contains("error")) {
            if (data["manual"].toBool() && !updateBusy() && !m_updateCanInstall) m_updateStatus = data["error"].toString();
        } else {
            m_updateAvailable = data["available"].toBool();
            m_updateVersion = data["version"].toString();
            if (!updateBusy() && !m_updateCanInstall) {
                m_updateState = "idle"; m_updateProgress = 0; m_updateDetails.clear();
                m_updateStatus = m_updateAvailable ? "发现新版本 " + m_updateVersion
                                                  : data["manual"].toBool() ? "已经是最新版本" : "";
            }
        }
        emit changed(); return;
    }
    const auto mode = data["mode"].toString(m_activeMode.isEmpty() ? currentMode() : m_activeMode);
    auto &state = forMode(mode);
    if (event == "local_cancelled") { m_pickerPending = false; emit changed(); return; }
    if (event == "cancelled") {
        if (mode == m_activeMode) m_busy = false;
        state.progress = 0; state.status = "已取消，可重试。";
        if (mode == m_activeMode) finishPending(event, data);
        emit changed(); return;
    }
    if (event == "preview") {
        const bool matching = m_active.inspect && mode == m_activeMode
                && workLinks(state.link) == QStringList{m_active.link};
        if (matching) state.preview = data.toVariantMap();
        state.hasTask = false;
        if (mode == m_activeMode) { m_busy = false; finishPending(event, data); }
        emit changed(); return;
    }
    if (event == "local_selected") {
        m_pickerPending = false; m_busy = true; m_activeMode = mode;
        state.hasTask = true; state.result = {}; state.logs.clear(); state.progress = -1;
        state.failed = false; state.title = data["title"].toString();
        state.status = "正在读取本地媒体…"; state.details.clear();
    } else if (event == "stage" || event == "login_source") {
        state.hasTask = true; state.status = data["message"].toString();
    } else if (event == "metadata") {
        state.title = data["title"].toString();
        state.details = data["content_type"] == "gallery" ? QString("%1 张图片 · %2 段实况").arg(data["image_count"].toInt()).arg(data["live_photo_count"].toInt())
                                                        : "原片时长 " + clockText(data["duration"].toDouble());
    } else if (event == "progress") {
        const double total = data["total"].toDouble();
        state.progress = total > 0 ? qMin(1.0, data["downloaded"].toDouble() / total) : -1;
        state.status = mode == "audio" ? "正在下载音轨…" : "正在下载画面与声音…";
        state.details = QString("%1 MB · %2 MB/s").arg(data["downloaded"].toDouble() / 1048576, 0, 'f', 1).arg(data["speed"].toDouble() / 1048576, 0, 'f', 1);
    } else if (event == "error") {
        state.hasTask = true; state.progress = 0; state.failed = true;
        const auto raw = data["message"].toString();
        state.logs += raw + '\n';
        const auto msg = raw.toLower();
        state.loginRequired = false;
        state.title = m_active.inspect ? "未能预览" : mode == "audio" ? "提取失败" : "未能完成";
        state.details.clear();
        if (msg.contains("no space") || msg.contains("enospc") || msg.contains("空间不足")) {
            state.status = "存储空间不足，请清理空间或更改保存位置。";
        } else if (msg.contains("timed out") || msg.contains("timeout") || msg.contains("connect")
                   || msg.contains("network") || msg.contains("resolve host") || msg.contains("网络")) {
            state.status = "无法连接站点，请检查网络后重试。";
        } else if (msg.contains("permission denied") || msg.contains("eacces")) {
            state.status = "无法读写文件，请重新授权保存目录。";
        } else {
            state.status = raw;
            state.status.remove(QRegularExpression("^ERROR:\\s*(?:\\[[^\\]]+\\]\\s*)?(?:[0-9]+:\\s*)?"));
            state.loginRequired = msg.contains("login") || msg.contains("sign in") ||
                    msg.contains("cookie") || msg.contains("登录") || msg.contains("验证码");
        }
        if (mode == m_activeMode || m_pickerPending) { m_busy = false; m_pickerPending = false; }
        if (mode == m_activeMode) finishPending(event, data);
    } else if (event == "complete") {
        state.hasTask = true; state.result = data; state.progress = 1; state.title = data["title"].toString();
        state.failed = false;
        if (mode == m_activeMode) m_busy = false;
        if (data["content_type"] == "gallery") {
            state.status = "导出完成";
            state.details = QString("%1 张图片 · %2 段实况 · %3 首配乐").arg(data["image_count"].toInt()).arg(data["live_photo_count"].toInt()).arg(data["music_count"].toInt());
        } else {
            const auto kind = data["kind"].toString(data["content_type"].toString());
            state.status = kind == "audio" ? "音频已保存" : kind == "image" ? "图片已保存" :
                           kind == "subtitle" ? "字幕已保存" : data.contains("subtitle_path") ? "视频和字幕已保存" : "视频已保存";
            const auto duration = data["duration"].toDouble();
            state.details = (duration > 0 ? clockText(duration) + " · " : "")
                    + QString("%1 MB").arg(data["size"].toDouble() / 1048576, 0, 'f', 1);
        }
        if (data["reused"].toBool()) state.status = "已保存过此作品，打开已有文件即可。";
        if (mode == m_activeMode) finishPending(event, data);
    } else if (event == "log") {
        state.logs += data["message"].toString() + '\n';
        if (state.logs.size() > 16000) state.logs = state.logs.right(12000);
    }
    emit changed();
}


static constexpr auto mediaLibrary = "com/localvideodownloader/app/MediaLibrary";
void Controller::organize(const QStringList &ids, const QString &action, const QString &value) {
    if (ids.isEmpty() || m_storageBusy) return;
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(mediaLibrary,"organize","(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)V",
        QJniObject::fromString(QString::fromUtf8(QJsonDocument(QJsonArray::fromStringList(ids)).toJson(QJsonDocument::Compact))).object<jstring>(),
        QJniObject::fromString(action).object<jstring>(), QJniObject::fromString(value).object<jstring>());
#endif
}
void Controller::processLocal(const QStringList &ids, const QVariantMap &options) {
    if (busy() || ids.isEmpty()) return;
#ifdef Q_OS_ANDROID
    m_pickerPending = true;
    setPage(0);
    QJniObject::callStaticMethod<void>(mediaLibrary,"processLocal","(Ljava/lang/String;Ljava/lang/String;)V",
        QJniObject::fromString(QString::fromUtf8(QJsonDocument(QJsonArray::fromStringList(ids)).toJson(QJsonDocument::Compact))).object<jstring>(),
        QJniObject::fromString(QString::fromUtf8(QJsonDocument(QJsonObject::fromVariantMap(options)).toJson(QJsonDocument::Compact))).object<jstring>());
#endif
}
void Controller::refreshLibrary() {
    m_libraryStatus.clear();
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(mediaLibrary,"requestSnapshot","()V");
#endif
}
void Controller::openLibraryItem(const QString &id) {
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(mediaLibrary,"open","(Ljava/lang/String;)V",QJniObject::fromString(id).object<jstring>());
#endif
}
void Controller::shareLibraryItem(const QString &id) {
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(mediaLibrary,"share","(Ljava/lang/String;)V",QJniObject::fromString(id).object<jstring>());
#endif
}
void Controller::removeLibraryItem(const QString &id) {
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(mediaLibrary,"remove","(Ljava/lang/String;)V",QJniObject::fromString(id).object<jstring>());
#endif
}
void Controller::extractLibraryAudio(const QString &id) {
    if (busy()) return;
    setPage(1);
    m_audio.options.remove("audioFormat");
#ifdef Q_OS_ANDROID
    m_pickerPending = true;
    QJniObject::callStaticMethod<void>(mediaLibrary,"extractAudio","(Ljava/lang/String;I)V",QJniObject::fromString(id).object<jstring>(),audioBitrate());
#endif
    emit changed();
}
void Controller::chooseSaveLocation() {
    if(busy())return;
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(mediaLibrary,"chooseDirectory","()V");
#endif
}
void Controller::resetSaveLocation() {
    if(busy())return;
#ifdef Q_OS_ANDROID
    QJniObject::callStaticMethod<void>(mediaLibrary,"resetDirectory","()V");
#endif
}
