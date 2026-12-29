package app.reelresearcher;

import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.FilenameFilter;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import org.json.JSONException;
import org.json.JSONObject;

/** Keeps shared links on the phone until the PC has confirmed them. */
final class Outbox {
    static final int SENT = 0, OFFLINE = 1, NOT_PAIRED = 2;
    private static final Object SENDING = new Object();
    private static final int JOB = 1;
    private static int counter = 0;

    private final Context context;
    private final File folder;

    Outbox(Context context) {
        this.context = context.getApplicationContext();
        folder = new File(this.context.getFilesDir(), "outbox");
        folder.mkdirs();
    }

    SharedPreferences settings() {
        return context.getSharedPreferences("pc", Context.MODE_PRIVATE);
    }

    boolean paired() {
        return settings().contains("token");
    }

    private static synchronized String nextName() {
        return String.format(java.util.Locale.ROOT, "%015d-%04d", System.currentTimeMillis(), counter++ % 10000);
    }

    void addText(String text) throws IOException {
        save(nextName(), text, null);
    }

    void addVideo(Uri uri, String text) throws IOException {
        String name = nextName();
        File video = new File(folder, name + ".video");
        try (InputStream in = context.getContentResolver().openInputStream(uri); OutputStream out = new FileOutputStream(video)) {
            if (in == null) throw new IOException("The video could not be opened");
            copy(in, out);
        } catch (IOException | RuntimeException error) {
            video.delete();
            throw new IOException(error);
        }
        save(name, text, video.getName());
    }

    /** The entry appears under its final name only when it is complete. */
    private void save(String name, String text, String video) throws IOException {
        File draft = new File(folder, name + ".draft");
        try (OutputStream out = new FileOutputStream(draft)) {
            JSONObject entry = new JSONObject().put("text", text == null ? "" : text);
            if (video != null) entry.put("video", video);
            out.write(entry.toString().getBytes(StandardCharsets.UTF_8));
        } catch (JSONException error) {
            throw new IOException(error);
        }
        if (!draft.renameTo(new File(folder, name + ".json"))) throw new IOException("The link could not be saved");
        schedule();
    }

    File[] waiting() {
        File[] found = folder.listFiles(new FilenameFilter() {
            @Override public boolean accept(File dir, String name) {
                return name.endsWith(".json");
            }
        });
        if (found == null) return new File[0];
        Arrays.sort(found);
        return found;
    }

    static JSONObject read(File entry) throws IOException, JSONException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        try (InputStream in = new FileInputStream(entry)) {
            copy(in, out);
        }
        return new JSONObject(new String(out.toByteArray(), StandardCharsets.UTF_8));
    }

    /** Sends everything in order. Must not run on the main thread. */
    int sendAll() {
        synchronized (SENDING) {
            if (!paired()) return NOT_PAIRED;
            for (File entry : waiting()) {
                int result;
                try {
                    result = send(entry);
                } catch (IOException error) {
                    result = OFFLINE;
                } catch (JSONException error) {
                    entry.delete();
                    continue;
                }
                if (result != SENT) {
                    schedule();
                    return result;
                }
            }
            JobScheduler jobs = context.getSystemService(JobScheduler.class);
            if (waiting().length == 0) jobs.cancel(JOB);
            return SENT;
        }
    }

    private int send(File entry) throws IOException, JSONException {
        JSONObject data = read(entry);
        File video = data.has("video") ? new File(folder, data.getString("video")) : null;
        HttpURLConnection connection = open(video == null ? "/share" : "/upload");
        try {
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            if (video == null) {
                byte[] body = new JSONObject().put("text", data.getString("text")).toString().getBytes(StandardCharsets.UTF_8);
                connection.setRequestProperty("Content-Type", "application/json");
                connection.setFixedLengthStreamingMode(body.length);
                try (OutputStream out = connection.getOutputStream()) {
                    out.write(body);
                }
            } else {
                connection.setReadTimeout(120000);
                connection.setRequestProperty("Content-Type", "application/octet-stream");
                connection.setRequestProperty("X-Name", "shared.mp4");
                connection.setRequestProperty("X-Text", Uri.encode(data.getString("text")));
                connection.setFixedLengthStreamingMode(video.length());
                try (InputStream in = new FileInputStream(video); OutputStream out = connection.getOutputStream()) {
                    copy(in, out);
                }
            }
            int status = connection.getResponseCode();
            if (status == 401) return NOT_PAIRED;
            // 413 and 422 mean the PC can never accept this entry, so keeping it would block the rest.
            if (status != 200 && status != 413 && status != 422) return OFFLINE;
            if (video != null) video.delete();
            entry.delete();
            return SENT;
        } finally {
            connection.disconnect();
        }
    }

    int ping() {
        if (!paired()) return NOT_PAIRED;
        try {
            HttpURLConnection connection = open("/ping");
            try {
                int status = connection.getResponseCode();
                return status == 200 ? SENT : status == 401 ? NOT_PAIRED : OFFLINE;
            } finally {
                connection.disconnect();
            }
        } catch (IOException error) {
            return OFFLINE;
        }
    }

    private HttpURLConnection open(String path) throws IOException {
        SharedPreferences pc = settings();
        URL url = new URL("http", pc.getString("host", ""), pc.getInt("port", 0), path);
        HttpURLConnection connection = (HttpURLConnection) url.openConnection();
        connection.setConnectTimeout(5000);
        connection.setReadTimeout(15000);
        connection.setInstanceFollowRedirects(false);
        connection.setRequestProperty("Authorization", "Bearer " + pc.getString("token", ""));
        return connection;
    }

    /** Android repeats this about every 15 minutes while something is waiting, also after a restart. */
    void schedule() {
        JobScheduler jobs = context.getSystemService(JobScheduler.class);
        if (jobs.getPendingJob(JOB) != null) return;
        jobs.schedule(new JobInfo.Builder(JOB, new ComponentName(context, SendJob.class))
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPeriodic(15 * 60 * 1000).setPersisted(true).build());
    }

    private static void copy(InputStream in, OutputStream out) throws IOException {
        byte[] block = new byte[64 * 1024];
        for (int n; (n = in.read(block)) > 0; ) out.write(block, 0, n);
    }
}
