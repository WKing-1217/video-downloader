package com.localvideodownloader.app;

/** Offline JVM test against the release classes and the SDK's android.jar. */
public final class MediaLibraryIdentityTest {
    private static int checks;
    private static void check(boolean value) {
        if (!value) throw new AssertionError("Failed export comparison " + checks);
        checks++;
    }
    public static void main(String[] args) {
        String base = "https://www.douyin.com/";
        String id = "1000000000000000001";
        String[] aliases = {base+"note/"+id, base+"slides/"+id, base+"video/"+id};
        for (String a : aliases) for (String b : aliases) {
            check(MediaLibrary.sameExport(a, "p", b, "p"));
            check(!MediaLibrary.sameExport(a, "p", b, "other"));
            check(!MediaLibrary.sameExport(a, "p", b+"1", "p"));
        }
        for (String other : new String[]{
                "https://www.douyin.com.invalid/note/"+id, "https://douyin.com/video/"+id,
                "http://www.douyin.com/note/"+id, "https://www.douyin.com:443/note/"+id,
                "https://www.douyin.com@invalid.test/note/"+id, base+"share/note/"+id,
                base+"note/"+id+"?x=1", base+"video/"+id+"#p", base+"note/"+id+"/",
                base+"video/"+id+"x", "https://www.tiktok.com/video/"+id}) {
            check(!MediaLibrary.sameExport(aliases[1], "p", other, "p"));
            check(!MediaLibrary.sameExport(other, "p", aliases[1], "p"));
        }
        String bili = "https://www.bilibili.com/video/BV123?p=";
        check(MediaLibrary.sameExport(bili+"1", "p", bili+"1", "p"));
        check(!MediaLibrary.sameExport(bili+"1", "p", bili+"2", "p"));
        check(!MediaLibrary.sameExport(aliases[0], "", aliases[0], ""));
        check(!MediaLibrary.sameExport("", "p", "", "p"));
        System.out.println(checks+" export identity checks passed");
    }
}
