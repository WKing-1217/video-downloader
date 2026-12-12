#include <QGuiApplication>
#include <QQmlApplicationEngine>
#include <QQmlContext>
#include <QQuickStyle>
#include "Controller.h"
#ifdef Q_OS_ANDROID
#include <QQuickImageProvider>
#include <QJniObject>

// The Android Qt build has no native TLS backend. Fetch public thumbnails
// through the platform HTTPS stack, asynchronously and without login cookies.
class ThumbnailProvider final : public QQuickImageProvider {
public:
    ThumbnailProvider() : QQuickImageProvider(QQuickImageProvider::Image, ForceAsynchronousImageLoading) {}
    QImage requestImage(const QString &id, QSize *size, const QSize &requested) override {
        const auto url = QString::fromUtf8(QByteArray::fromBase64(id.toLatin1(), QByteArray::Base64UrlEncoding));
        const auto data = QJniObject::callStaticObjectMethod("com/localvideodownloader/app/DownloadBridge",
            "thumbnail", "(Ljava/lang/String;)Ljava/lang/String;", QJniObject::fromString(url).object<jstring>());
        if (!data.isValid()) return {};
        auto image = QImage::fromData(QByteArray::fromBase64(data.toString().toLatin1()), "JPEG");
        if (size) *size = image.size();
        if (requested.isValid() && (image.width() > requested.width() || image.height() > requested.height()))
            image = image.scaled(requested, Qt::KeepAspectRatio, Qt::SmoothTransformation);
        return image;
    }
};
#endif

int main(int argc, char *argv[]) {
    QGuiApplication app(argc, argv);
    app.setApplicationName("视频下载器");
    app.setOrganizationName("LocalVideoDownloader");
    QQuickStyle::setStyle("Basic");
    Controller controller;
    QQmlApplicationEngine engine;
#ifdef Q_OS_ANDROID
    engine.addImageProvider("preview", new ThumbnailProvider);
#endif
    engine.rootContext()->setContextProperty("downloadApp", &controller);
    QObject::connect(&engine, &QQmlApplicationEngine::objectCreationFailed,
                     &app, [] { QCoreApplication::exit(1); }, Qt::QueuedConnection);
    engine.loadFromModule("VideoDownloader", "Main");
    return app.exec();
}
