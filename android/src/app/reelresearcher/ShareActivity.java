package app.reelresearcher;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.widget.Toast;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Pattern;

/** The entry in Android's share menu. It has no screen: it saves, confirms and closes. */
public final class ShareActivity extends Activity {
    private static final Pattern SUPPORTED = Pattern.compile(
            "https?://([\\w-]+\\.)*(instagram\\.com|instagr\\.am|youtube\\.com|youtu\\.be)/\\S+", Pattern.CASE_INSENSITIVE);

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Intent intent = getIntent();
        final StringBuilder text = new StringBuilder();
        final List<Uri> videos = new ArrayList<Uri>();
        if (Intent.ACTION_SEND.equals(intent.getAction())) {
            append(text, intent.getCharSequenceExtra(Intent.EXTRA_TEXT));
            Uri video = intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (video != null) videos.add(video);
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(intent.getAction())) {
            ArrayList<CharSequence> texts = intent.getCharSequenceArrayListExtra(Intent.EXTRA_TEXT);
            if (texts != null) for (CharSequence one : texts) append(text, one);
            ArrayList<Uri> many = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (many != null) videos.addAll(many);
        }
        for (Uri video : videos) {
            // Another app could otherwise point this at the app's own private files.
            if (!"content".equals(video.getScheme()) || getPackageName().equals(video.getAuthority())) {
                say(this, "This video cannot be read.");
                finish();
                return;
            }
        }
        if (videos.isEmpty() && !SUPPORTED.matcher(text).find()) {
            say(this, "Only Instagram and YouTube links can be added.");
            finish();
            return;
        }
        final Outbox outbox = new Outbox(this);
        if (!videos.isEmpty()) say(this, "Saving the video…");
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    if (videos.isEmpty()) outbox.addText(text.toString());
                    for (Uri video : videos) outbox.addVideo(video, text.toString());
                } catch (IOException error) {
                    say(ShareActivity.this, "It could not be saved: " + error.getMessage());
                    finish();
                    return;
                }
                finish();
                int result = outbox.sendAll();
                say(getApplicationContext(), result == Outbox.SENT ? "Sent to your PC"
                        : result == Outbox.OFFLINE ? "Saved. It will be sent when your PC is on."
                        : "Saved. Connect this app to your PC first.");
            }
        }).start();
    }

    private static void append(StringBuilder text, CharSequence more) {
        if (more != null && more.length() > 0) text.append(text.length() > 0 ? "\n" : "").append(more);
    }

    private static void say(final Context context, final String message) {
        new Handler(Looper.getMainLooper()).post(new Runnable() {
            @Override public void run() {
                Toast.makeText(context.getApplicationContext(), message, Toast.LENGTH_LONG).show();
            }
        });
    }
}
