package com.localvideodownloader.app;

import android.app.*;
import android.content.*;
import android.net.*;
import android.os.*;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.provider.DocumentsContract;
import android.database.Cursor;
import android.webkit.MimeTypeMap;
import com.yausername.youtubedl_android.YoutubeDL;
import com.yausername.ffmpeg.FFmpeg;
import org.json.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import java.util.concurrent.*;

public class DownloadService extends Service {
    private static volatile java.lang.Process process;
    private static volatile boolean canceled;
    private static final java.util.concurrent.atomic.AtomicLong cancellation = new java.util.concurrent.atomic.AtomicLong();
    static long generation() { return cancellation.get(); }
    private static volatile boolean active;
    private static final String CHANNEL="downloads";
    private final ExecutorService executor=Executors.newSingleThreadExecutor();
    private boolean running;
    public static boolean isRunning() { return active; }
    @Override public IBinder onBind(Intent intent) { return null; }
    @Override public void onCreate() {
        super.onCreate();
        getSystemService(NotificationManager.class).createNotificationChannel(new NotificationChannel(CHANNEL,"视频下载",NotificationManager.IMPORTANCE_LOW));
    }
    @Override public int onStartCommand(Intent intent,int flags,int id) {
        String mode = intent == null ? "video" : intent.getStringExtra("mode");
        if (mode == null) mode = "video";
        if(MediaLibrary.isStorageBusy()) { DownloadBridge.error(mode,"正在迁移保存位置，完成后即可下载。"); return START_NOT_STICKY; }
        if (active) { DownloadBridge.error(mode,"已有任务正在处理，请等待完成或取消后再操作。"); return START_NOT_STICKY; }
        startForeground(1,notification("正在准备下载…"));
        if (!running && intent!=null) {
            running=true; active=true; canceled=false;
            // A pause may have arrived while Android was starting the service.
            if (intent.hasExtra("generation") && intent.getLongExtra("generation",0)!=generation()) canceled=true;
            executor.execute(() -> runDownload(intent));
        }
        return START_NOT_STICKY;
    }
    private Notification notification(String text) {
        PendingIntent open=PendingIntent.getActivity(this,0,new Intent(this,MainActivity.class),PendingIntent.FLAG_IMMUTABLE|PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(this,CHANNEL).setSmallIcon(R.drawable.ic_download)
                .setContentTitle("视频下载器").setContentText(text).setContentIntent(open).setOngoing(true).build();
    }
    private void copyAssetTree(String source,File dest) throws IOException {
        String[] names=getAssets().list(source);
        if (names!=null && names.length>0) {
            if (!dest.exists() && !dest.mkdirs()) throw new IOException("Cannot create runtime folder");
            for(String name:names) copyAssetTree(source+"/"+name,new File(dest,name));
        } else {
            try(InputStream in=getAssets().open(source);OutputStream out=new FileOutputStream(dest)) { transfer(in,out); }
        }
    }
    static void transfer(InputStream in,OutputStream out) throws IOException {
        byte[] buffer=new byte[256*1024];int count;
        while((count=in.read(buffer))!=-1) {
            if(canceled) throw new InterruptedIOException("任务已取消");
            out.write(buffer,0,count);
        }
    }
    static String displayName(Context context, Uri uri) {
        try(Cursor cursor=context.getContentResolver().query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null)) {
            if(cursor!=null && cursor.moveToFirst()) {
                String name=cursor.getString(0);
                if(name!=null && !name.isEmpty()) return name;
            }
        } catch(Exception ignored) { }
        return "本地视频.mp4";
    }
    private File importVideo(Uri uri, String name, File directory) throws IOException {
        if(!directory.mkdirs()) throw new IOException("无法准备本地视频");
        String safe=name.replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]","_");
        if(safe.isEmpty() || safe.equals(".") || safe.equals("..")) safe="本地视频.mp4";
        if(safe.length()>100) safe=safe.substring(0,90)+".mp4";
        File imported=new File(directory,safe);
        try(InputStream in=getContentResolver().openInputStream(uri);OutputStream out=new FileOutputStream(imported)) {
            if(in==null) throw new IOException("无法读取所选视频");
            byte[] buffer=new byte[256*1024];int count;
            while((count=in.read(buffer))!=-1) {
                if(canceled) throw new InterruptedIOException("任务已取消");
                out.write(buffer,0,count);
            }
        }
        return imported;
    }
    private void clearImported(File directory) {
        if(directory==null) return;
        File[] files=directory.listFiles();
        if(files!=null) for(File file:files) file.delete();
        directory.delete();
    }
    private static void addOptions(List<String> command,JSONObject options,String mode) throws JSONException {
        if (options.optBoolean("inspect")) command.add("--inspect-post");
        if ("audio".equals(mode)) {
            Collections.addAll(command,"--audio-format",options.optString("audioFormat","mp3"));
            return;
        }
        Collections.addAll(command,"--quality",String.valueOf(options.optInt("quality",0)),
                "--asset-kind",options.optString("asset","all"),
                "--subtitle",options.optString("subtitle","off"),
                "--subtitle-lang",options.optString("lang","auto"));
        if (options.optBoolean("fps")) command.add("--high-fps");
        String indices=options.optString("indices");
        if (!indices.isEmpty()) Collections.addAll(command,"--gallery-indices",indices);
    }
    private void addTool(List<String> command,JSONObject spec,File folder,File output) throws Exception {
        String op=spec.getString("op");
        Collections.addAll(command,"--local-tools","--op",op,"--output",output.getAbsolutePath());
        for(String field:Arrays.asList("start","end","format","target-mb","seconds")) {
            String value=spec.optString(field).trim();
            if (!value.isEmpty()) Collections.addAll(command,"--"+field,value);
        }
        JSONArray assets=MediaLibrary.toolSources(this,spec.getJSONArray("ids"),op);
        if (!folder.mkdirs()) throw new IOException("无法创建媒体工作区。");
        ArrayList<String> sources=new ArrayList<>();
        for(int n=0;n<assets.length();n++) {
            JSONObject file=assets.getJSONObject(n);
            String name=file.optString("display_name","media.bin");
            int dot=name.lastIndexOf('.');
            String ext=dot<0 ? ".bin":name.substring(dot);
            if (!ext.matches("\\.[a-zA-Z0-9]{1,8}")) ext=".bin";
            String base=(dot>0 ? name.substring(0,dot) : "媒体").replaceAll("[^\\p{L}\\p{N}_ -]","_").trim();
            if (base.isEmpty()) base="媒体";
            if (base.codePointCount(0,base.length())>32) base=base.substring(0,base.offsetByCodePoints(0,32));
            File imported=new File(folder,n+"-"+base+ext);
            try(InputStream in=getContentResolver().openInputStream(Uri.parse(file.getString("public_uri")));
                OutputStream out=new FileOutputStream(imported)) {
                if (in==null) throw new IOException("无法读取所选媒体。");
                transfer(in,out);
            }
            String role=file.optString("role");
            if (role.equals("music") || role.equals("subtitle"))
                Collections.addAll(command,"--"+role,imported.getAbsolutePath());
            else sources.add(imported.getAbsolutePath());
        }
        command.addAll(sources);
    }
    private void runDownload(Intent job) {
        String text=job.getStringExtra("text");
        String mode=job.getStringExtra("mode");
        if(mode==null) mode="video";
        File importedDirectory=null;
        boolean complete=false, errorReported=false;
        try {
            if (canceled) return;
            String videoFormat=job.getStringExtra("video_format"), imageFormat=job.getStringExtra("image_format");
            int bitrate=job.getIntExtra("audio_bitrate",192);
            JSONObject options=job.hasExtra("options") ? new JSONObject(job.getStringExtra("options")) : new JSONObject();
            if(videoFormat==null) videoFormat="mp4";
            if(imageFormat==null) imageFormat="png";
            if(!Arrays.asList("video","audio").contains(mode)
                    || !Arrays.asList("mp4","mkv","mov","webm").contains(videoFormat)
                    || !Arrays.asList("png","jpg","webp","original").contains(imageFormat)
                    || !Arrays.asList(128,192,256,320).contains(bitrate)) throw new IOException("导出设置无效，请重新选择格式。");
            YoutubeDL.getInstance().init(this);
            FFmpeg.getInstance().init(this);
            File base=new File(getNoBackupFilesDir(),"youtubedl-android");
            File engine=new File(getFilesDir(),"engine");
            copyAssetTree("engine",engine);
            File output=new File(getFilesDir(),"media");
            if (!output.exists()) output.mkdirs();
            String libs=getApplicationInfo().nativeLibraryDir;
            File packages=new File(base,"packages");
            String pythonHome=new File(packages,"python/usr").getAbsolutePath();
            ArrayList<String> command=new ArrayList<>();
            command.add(libs+"/libpython.so");command.add(new File(engine,"android_bootstrap.py").getAbsolutePath());
            String sourceUri=job.getStringExtra("source_uri");
            boolean localTool=job.hasExtra("tool");
            if(localTool) {
                importedDirectory=new File(getCacheDir(),"tool-input-"+UUID.randomUUID());
                addTool(command,new JSONObject(job.getStringExtra("tool")),importedDirectory,output);
            } else if(sourceUri!=null) {
                importedDirectory=new File(getCacheDir(),"audio-input-"+UUID.randomUUID());
                String sourceName=job.getStringExtra("source_name");
                File imported=importVideo(Uri.parse(sourceUri),sourceName==null ? "本地视频.mp4" : sourceName,importedDirectory);
                command.add("--extract-audio");command.add(imported.getAbsolutePath());
                if (job.hasExtra("audio_format")) Collections.addAll(command,"--audio-format",job.getStringExtra("audio_format"));
            } else {
                if(text==null || text.trim().isEmpty()) throw new IOException("请提供作品链接或本地视频。");
                command.add(text);command.add("--no-browser-cookies");command.add("--session-stdin");
                addOptions(command,options,mode);
            }
            if (!localTool) Collections.addAll(command,"--mode",mode,"--video-format",videoFormat,"--image-format",imageFormat,"--audio-bitrate",String.valueOf(bitrate));
            ProcessBuilder builder=new ProcessBuilder(command);
            Map<String,String> env=builder.environment();
            env.put("LD_LIBRARY_PATH",libs+":"+new File(packages,"python/usr/lib")+":"+new File(packages,"ffmpeg/usr/lib"));
            env.put("PYTHONHOME",pythonHome);env.put("HOME",getFilesDir().getAbsolutePath());
            env.put("SSL_CERT_FILE",new File(engine,"cacert.pem").getAbsolutePath());
            env.put("TMPDIR",getCacheDir().getAbsolutePath());env.put("PYTHONUNBUFFERED","1");
            env.put("VIDEO_DOWNLOADER_OUTPUT",output.getAbsolutePath());
            env.put("VIDEO_DOWNLOADER_NATIVE_LIBS",libs);
            ProxyInfo proxy=getSystemService(ConnectivityManager.class).getDefaultProxy();
            boolean explicitProxy=false;
            for(String proxyKey:new String[]{"HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","http_proxy","https_proxy","all_proxy"})
                if(env.get(proxyKey)!=null && !env.get(proxyKey).isEmpty())explicitProxy=true;
            env.remove("VIDEO_DOWNLOADER_AUTO_PROXY");
            if(!explicitProxy && proxy!=null && proxy.getHost()!=null) {
                String address="http://"+proxy.getHost()+":"+proxy.getPort();
                env.put("HTTP_PROXY",address);env.put("HTTPS_PROXY",address);
                // Only automatically inherited system proxies may be bypassed
                // by domestic Douyin album endpoints, matching Windows routing.
                env.put("VIDEO_DOWNLOADER_AUTO_PROXY","1");
            }
            File errors=new File(getCacheDir(),"worker-stderr.txt");builder.redirectError(errors);
            if(canceled) return;
            process=builder.start();
            try(OutputStream stdin=process.getOutputStream();
                BufferedReader reader=new BufferedReader(new InputStreamReader(process.getInputStream(),StandardCharsets.UTF_8))) {
                String line;
                while((line=reader.readLine())!=null) {
                    if(canceled) break;
                    JSONObject event;
                    try {event=new JSONObject(line);} catch(JSONException ignored) {continue;}
                    event.put("mode",mode);
                    String type=event.optString("event");
                    if(type.equals("resolved")) {
                        JSONObject existing=options.optBoolean("inspect") || options.optBoolean("force") ? null :
                                MediaLibrary.findExport(this,event.optString("source_url"),options.optString("profile"));
                        if (existing!=null) {
                            existing.put("event","complete").put("reused",true).put("mode",mode);
                            DownloadBridge.result=existing;DownloadBridge.results.put(mode,existing);
                            complete=true;
                            DownloadBridge.emit(existing.toString());
                        } else {
                            String site=DownloadBridge.platformKey(text);
                            if (!site.equals(event.optString("platform"))) site="";
                            stdin.write(DownloadBridge.session(site).toString().getBytes(StandardCharsets.UTF_8));
                        }
                        stdin.close();
                        continue;
                    }
                    if(type.equals("preview")) complete=true;
                    if(type.equals("error")) errorReported=true;
                    if(type.equals("complete")) {
                        event.put("profile",options.optString("profile"));
                        if (localTool) event.put("title",job.getStringExtra("tool_title"));
                        getSystemService(NotificationManager.class).notify(1,notification("正在保存作品…"));
                        publish(event);
                        try { MediaLibrary.record(this,event); }
                        catch(Exception historyError) {
                            // A catalogue error must not turn committed public files
                            // into a failed download that the user would duplicate.
                            DownloadBridge.emit(new JSONObject().put("event","log").put("mode",mode)
                                    .put("message","作品已保存，作品列表暂时未能更新。").toString());
                        }
                        // Once MediaStore commit succeeds, completion wins a late cancel.
                        DownloadBridge.result=event;DownloadBridge.results.put(mode,event);complete=true;
                        try(Writer out=new OutputStreamWriter(new FileOutputStream(new File(getFilesDir(),"last-result.json")),StandardCharsets.UTF_8)) { out.write(event.toString(2)); }
                        catch(IOException ignored) { /* Public media is already complete; private history is optional. */ }
                        cleanupPublishedPrivate(event);
                    }
                    DownloadBridge.emit(event.toString());
                }
            }
            int code=process.waitFor();
            if(!canceled && !complete && !errorReported && code!=0) DownloadBridge.error(mode,"处理进程异常退出（"+code+"），请重试。");
            else if(!canceled && !complete && !errorReported) DownloadBridge.error(mode,"没有取得可验证的文件，请重试。");
        } catch(Exception e) {
            if(!canceled) DownloadBridge.error(mode,"处理失败："+e.getMessage());
        } finally {
            if(process!=null && process.isAlive()) process.destroy();
            process=null;running=false;
            clearImported(importedDirectory);
            if(canceled && !complete) {
                try { DownloadBridge.emit(new JSONObject().put("event","cancelled").put("mode",mode).toString()); }
                catch(JSONException ignored) { }
            }
            active=false;
            stopForeground(STOP_FOREGROUND_REMOVE);stopSelf();
        }
    }
    private void publish(JSONObject result) throws Exception {
        JSONArray assets=result.optJSONArray("assets");
        String folder="Download/视频下载器/";
        ArrayList<Uri> pending=new ArrayList<>();
        try {
            if(assets!=null) {
                if(assets.length()==0) throw new IOException("作品中没有可保存的媒体");
                int images=0, livePhotos=0, music=0;
                for(int n=0;n<assets.length();n++) {
                    String kind=assets.getJSONObject(n).optString("kind");
                    if(kind.equals("image")) images++;
                    else if(kind.equals("live_photo")) livePhotos++;
                    else if(kind.equals("music")) music++;
                }
                if(images!=result.optInt("image_count",images)
                        || livePhotos!=result.optInt("live_photo_count",livePhotos)
                        || music!=result.optInt("music_count",music))
                    throw new IOException("图文作品的图片或实况片段不完整，未发布成品");
                folder+=new File(result.getString("path")).getName()+"/";
                for(int n=0;n<assets.length();n++) pending.add(publishFile(assets.getJSONObject(n),folder));
            } else pending.add(publishFile(result,folder));
            if (!result.optString("subtitle_path").isEmpty()) {
                JSONObject sub=new JSONObject().put("path",result.getString("subtitle_path"))
                    .put("kind","subtitle").put("title",result.optString("title")+" · 字幕");
                pending.add(publishFile(sub,folder));
                result.put("subtitle_file",sub);
            }
            if(canceled) throw new InterruptedIOException("任务已取消");
            if(Build.VERSION.SDK_INT>=29) for(Uri uri:pending) {
                if(canceled) throw new InterruptedIOException("任务已取消");
                if(DocumentsContract.isDocumentUri(this,uri)) continue;
                ContentValues ready=new ContentValues();ready.put(MediaStore.Downloads.IS_PENDING,0);
                if(getContentResolver().update(uri,ready,null,null)!=1) throw new IOException("未能完成媒体保存");
            }
        } catch(Exception e) {
            if(Build.VERSION.SDK_INT>=29) for(Uri uri:pending) {
                try {MediaLibrary.deleteUri(this,uri);} catch(Exception ignored) { }
            }
            throw e;
        }
    }
    private Uri publishFile(JSONObject asset,String folder) throws Exception {
        if(canceled) throw new InterruptedIOException("任务已取消");
        File file=new File(asset.getString("path"));
        File privateMedia=new File(getFilesDir(),"media").getCanonicalFile();
        String root=privateMedia.getPath()+File.separator;
        if(!file.getCanonicalPath().startsWith(root) || !file.isFile() || file.length()<=0)
            throw new IOException("下载媒体无效，未发布文件");
        long declared=asset.optLong("size",file.length());
        if(declared!=file.length()) throw new IOException("下载媒体大小校验失败");
        String name=file.getName();
        int dot=name.lastIndexOf('.');
        String ext=dot>=0 ? name.substring(dot+1).toLowerCase(Locale.ROOT) : "";
        String mime=MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
        if(ext.equalsIgnoreCase("mp3")) mime="audio/mpeg";
        else if(ext.equals("m4a")) mime="audio/mp4";
        else if(ext.equals("opus")) mime="audio/opus";
        else if(ext.equals("mka")) mime="audio/x-matroska";
        else if(ext.equals("flac")) mime="audio/flac";
        else if(ext.equals("srt")) mime="application/x-subrip";
        else if(ext.equals("vtt")) mime="text/vtt";
        else if(ext.equals("txt")) mime="text/plain";
        else if(ext.equals("avif")) mime="image/avif";
        else if(ext.equals("heic")) mime="image/heic";
        else if(ext.equals("mkv")) mime="video/x-matroska";
        else if(ext.equals("mov")) mime="video/quicktime";
        else if(ext.equals("webm")) mime="video/webm";
        if(mime==null) mime="application/octet-stream";
        if(MediaLibrary.outputTree(this)!=null) {
            // SAF copies are verified by the same shared destination helper.
            asset.put("mime",mime);asset.put("display_name",name);
            return MediaLibrary.publishToTree(this,asset,folder);
        }
        Uri published;
        if(Build.VERSION.SDK_INT>=29) {
            ContentValues row=new ContentValues();row.put(MediaStore.Downloads.DISPLAY_NAME,file.getName());
            row.put(MediaStore.Downloads.MIME_TYPE,mime);row.put(MediaStore.Downloads.RELATIVE_PATH,folder);
            row.put(MediaStore.Downloads.IS_PENDING,1);
            Uri uri=getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI,row);
            if(uri==null) throw new IOException("系统下载目录不可写");
            try {
                try(InputStream in=new FileInputStream(file);OutputStream out=getContentResolver().openOutputStream(uri)) {
                    if(out==null) throw new IOException("无法保存文件");
                    transfer(in,out);
                }
                // Verify the actual public copy before clearing IS_PENDING.
                // A LivePhoto is a separate video, not its static cover image.
                MessageDigest digest=MessageDigest.getInstance("SHA-256");
                long copied=0;
                try(InputStream in=getContentResolver().openInputStream(uri)) {
                    if(in==null) throw new IOException("无法读取保存后的媒体");
                    byte[] buffer=new byte[256*1024];int count;
                    while((count=in.read(buffer))!=-1) {
                        if(canceled) throw new InterruptedIOException("任务已取消");
                        copied+=count;digest.update(buffer,0,count);
                    }
                }
                if(copied!=declared) throw new IOException("保存的媒体不完整");
                StringBuilder actual=new StringBuilder();
                for(byte value:digest.digest()) actual.append(String.format(Locale.ROOT,"%02x",value&0xff));
                String expected=asset.optString("sha256");
                if(!expected.isEmpty() && !actual.toString().equalsIgnoreCase(expected))
                    throw new IOException("保存的媒体校验失败");
                asset.put("sha256",actual.toString());
                asset.put("public_uri",uri.toString());
                published=uri;
            } catch(Exception e) {getContentResolver().delete(uri,null,null);throw e;}
        } else {
            // API 28 needs no broad storage access: expose the verified app file.
            Uri uri=androidx.core.content.FileProvider.getUriForFile(this,getPackageName()+".qtprovider",file);
            asset.put("public_uri",uri.toString());
            published=uri;
        }
        asset.put("display_name",file.getName());asset.put("mime",mime);
        return published;
    }
    private void cleanupPublishedPrivate(JSONObject result) {
        // The public URIs are committed and recorded before removing only the
        // exact worker-created exports. Never recurse through a media folder.
        try {
            File media=new File(getFilesDir(),"media").getCanonicalFile();
            String prefix=media.getPath()+File.separator;
            JSONArray assets=result.optJSONArray("assets");
            ArrayList<JSONObject> files=new ArrayList<>();
            if(assets!=null) for(int n=0;n<assets.length();n++) files.add(assets.getJSONObject(n));
            else files.add(result);
            if (result.has("subtitle_file")) files.add(result.getJSONObject("subtitle_file"));
            for(JSONObject asset:files) {
                String publicValue=asset.optString("public_uri");
                if(publicValue.isEmpty() || !publicValue.startsWith("content://")) continue;
                File file=new File(asset.optString("path")).getCanonicalFile();
                if(file.getPath().startsWith(prefix) && file.isFile()) file.delete();
            }
            if(assets!=null) {
                File album=new File(result.optString("path")).getCanonicalFile();
                if(album.getPath().startsWith(prefix) && album.isDirectory()) album.delete();
            }
        } catch(Exception ignored) { /* Public result remains valid if cleanup is temporarily blocked. */ }
    }
    public static void cancelDownload() {
        cancellation.incrementAndGet();
        canceled=true;
        java.lang.Process p=process;
        if(p!=null) {
            p.destroy();
            new Thread(() -> {
                try { if(!p.waitFor(1,TimeUnit.SECONDS)) p.destroyForcibly(); }
                catch(InterruptedException ignored) { p.destroyForcibly(); }
            }).start();
        }
    }
    @Override public void onDestroy() { executor.shutdown();super.onDestroy(); }
}
