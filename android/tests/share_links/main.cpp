#include "../../Controller.cpp"
#include <QCoreApplication>
#include <QTemporaryDir>
#include <QDebug>
#include <cstdio>

int main(int argc, char **argv) {
    QCoreApplication app(argc, argv);
    QTemporaryDir temporary;
    if (!temporary.isValid()) return 2;
    qputenv("VD_QUEUE_FILE", temporary.filePath("controller.ini").toUtf8());
    Controller controller;
    const QString share = QString::fromUtf8(R"(4.69 复制打开抖音，看看【终倦鸟归栖的作品】你能在海水里找到我的那滴眼泪我就原谅你，但 其实只... https\://v.douyin.com/DDd0wBwVQEM/ R@X.Mw 08/14 WzG:/ :7pm)");
    int checks = 0;
    auto require = [&checks](bool result, const char *label) {
        if (!result) qFatal("Failed: %s", label);
        ++checks;
    };
    controller.setLink(share);
    require(controller.platform() == QString::fromUtf8("抖音"), "escaped full share recognized");
    require(controller.link() == share, "original input preserved");
    require(queueIdentity(share) == "https://v.douyin.com/DDd0wBwVQEM", "queue identity normalized");
    require(queueIdentity(share) == queueIdentity("https://v.douyin.com/DDd0wBwVQEM/"), "escaped and plain links deduplicate");
    controller.setPage(1);
    controller.setLink(share);
    require(controller.platform() == QString::fromUtf8("抖音"), "MP3 page recognizes escaped share");
    controller.setLink(R"(HTTPS\://v.douyin.com/DDd0wBwVQEM/)");
    require(controller.platform() == QString::fromUtf8("抖音"), "case insensitive scheme");
    controller.setLink(R"(https\://v.douyin.com.evil.example/DDd0wBwVQEM/)");
    require(controller.platform().isEmpty(), "lookalike host rejected");
    controller.setLink(R"(https\://user@v.douyin.com/DDd0wBwVQEM/)");
    require(controller.platform().isEmpty(), "userinfo rejected");
    require(normalizedShareText(R"(https://v.douyin.com/test/?x=a\:b)") == R"(https://v.douyin.com/test/?x=a\:b)", "query preserved");
    require(normalizedShareText(R"(xhttps\://v.douyin.com/test/)") == R"(xhttps\://v.douyin.com/test/)", "word boundary preserved");
    for (const QString &sample : QStringList{"https://xhslink.com/a/abcde", "https://weibo.com/123/ABcD",
            "https://www.tiktok.com/@demo/video/123456789", "https://www.ixigua.com/123456789",
            "https://www.pinterest.com/pin/1234567"}) {
        require(!workLinks(sample).isEmpty(), "additional supported hosts");
    }
    require(queueIdentity("https://www.douyin.com/note/1000000000000000001") ==
            queueIdentity("https://www.douyin.com/?modal_id=1000000000000000001"), "canonical album identity");
    require(workLinks("https://v.douyin.com/abc/，https://b23.tv/aBcD").size() == 2, "Chinese punctuation between links");
    require(workLinks("https://v.douyin.com/abc/https://b23.tv/aBcD").size() == 2, "adjacent links");
    require(workLinks("https://www.bilibili.com/bangumi/play/ss2345").isEmpty(), "season rejected");
    require(workLinks("https://www.bilibili.com/bangumi/play/ep2345").size()==1, "episode accepted");
    require(queueIdentity("https://www.bilibili.com/video/BV1xx?p=1") !=
            queueIdentity("https://www.bilibili.com/video/BV1xx?p=2"), "preserve episode");
    controller.setPage(0);
    controller.pauseQueue(true);
    controller.setLink("https://www.youtube.com/playlist?list=PL23_test");
    require(controller.platform()=="YouTube", "playlist permits preview");
    controller.start();
    require(controller.queuedCount()==0, "playlist never downloaded wholesale");
    require(workLinks("https://www.youtube.com/playlist?list=abcd&v=123").isEmpty(), "ambiguous playlist rejected");
    controller.setLink(share + " https://v.douyin.com/DDd0wBwVQEM/?secret=dontpersist https://b23.tv/aBcD?secret=dontpersist");
    controller.start();
    require(controller.queuedCount() == 2, "batch deduplication");
    require(!settings().value("pendingV2").toByteArray().contains("dontpersist"), "never persist tracking query");
    controller.setOptions({{"quality",720}});
    controller.start();
    require(controller.queuedCount() == 4, "distinct export options");
    controller.setOptions({{"asset","images"},{"quality",720},{"subtitle","vtt"},{"indices","1,2"}});
    require(!controller.options().contains("quality") && !controller.options().contains("subtitle") &&
            controller.options()["indices"].toString() == "1,2", "asset options consistent");
    controller.setLink("https://v.douyin.com/DDd0wBwVQEM/");
    require(!controller.options().contains("indices"), "new link clears photo selection");
    const auto last = controller.tasks().last().toMap()["id"].toString();
    controller.editQueue(last, "first");
    require(controller.tasks().first().toMap()["id"] == last, "reorder");
    Controller reopened;
    require(reopened.queuePaused() && reopened.queuedCount() == 4, "restore without starting network");
    require(reopened.tasks().first().toMap()["id"] == last, "restore order");
    reopened.editQueue(last,"remove");
    require(reopened.queuedCount() == 3, "remove selected");
    reopened.setPage(1);
    reopened.setLink(share);
    reopened.start();
    require(reopened.queuedCount() == 1, "video and audio queues independent");
    reopened.clearQueue();
    reopened.setPage(0);
    require(reopened.queuedCount() == 3, "clear only this mode");
    reopened.clearQueue();
    require(reopened.tasks().isEmpty() && !settings().contains("pendingV2"), "empty checkpoint cleared");
    std::printf("%d share-link and queue checks passed\n", checks);
    return 0;
}
