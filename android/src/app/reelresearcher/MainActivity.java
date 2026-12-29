package app.reelresearcher;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.File;
import org.json.JSONObject;

/** Shows whether the PC can be reached and what is still waiting. */
public final class MainActivity extends Activity {
    private Outbox outbox;
    private TextView status, list;
    private Button send;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        outbox = new Outbox(this);
        int pad = Math.round(24 * getResources().getDisplayMetrics().density);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(pad, pad, pad, pad);
        status = new TextView(this);
        status.setTextSize(18);
        list = new TextView(this);
        list.setTextSize(15);
        list.setPadding(0, pad, 0, pad);
        send = new Button(this);
        send.setText("Send now");
        send.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                refresh(true);
            }
        });
        page.addView(status);
        page.addView(list);
        page.addView(send, new LinearLayout.LayoutParams(-2, -2));
        ScrollView scroll = new ScrollView(this);
        scroll.addView(page);
        setContentView(scroll);
        if (saved == null) pair(getIntent());
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        pair(intent);
    }

    @Override protected void onResume() {
        super.onResume();
        refresh(true);
    }

    /** Any web page could open this link, so the person confirms it and only Tailscale addresses are accepted. */
    private void pair(Intent intent) {
        final Uri link = intent.getData();
        if (link == null || !"pair".equals(link.getHost())) return;
        final String host = link.getQueryParameter("host"), token = link.getQueryParameter("token");
        int number;
        try {
            number = Integer.parseInt(String.valueOf(link.getQueryParameter("port")));
        } catch (NumberFormatException error) {
            number = 0;
        }
        final int port = number;
        if (host == null || !host.matches("100\\.(6[4-9]|[7-9]\\d|1[01]\\d|12[0-7])\\.\\d{1,3}\\.\\d{1,3}") || token == null || token.isEmpty() || port < 1 || port > 65535) {
            new AlertDialog.Builder(this).setMessage("This is not a valid connection code.").setPositiveButton("OK", null).show();
            return;
        }
        new AlertDialog.Builder(this).setTitle("Connect to this PC?")
                .setMessage("Everything you share to Reel Researcher will be sent to " + host + ".")
                .setNegativeButton("Cancel", null)
                .setPositiveButton("Connect", new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) {
                        outbox.settings().edit().putString("host", host).putInt("port", port).putString("token", token).apply();
                        refresh(true);
                    }
                }).show();
    }

    private void refresh(final boolean sendFirst) {
        send.setEnabled(false);
        status.setText(outbox.paired() ? "Looking for your PC…" : "Not connected yet. Open the Phone page on your PC and scan the code.");
        new Thread(new Runnable() {
            @Override public void run() {
                int result = sendFirst ? outbox.sendAll() : Outbox.SENT;
                if (result == Outbox.SENT) result = outbox.ping();
                final int reached = result;
                final StringBuilder lines = new StringBuilder();
                File[] waiting = outbox.waiting();
                for (File entry : waiting) {
                    try {
                        JSONObject data = Outbox.read(entry);
                        lines.append("• ").append(data.has("video") ? "Saved video" : data.getString("text").trim()).append("\n\n");
                    } catch (Exception unreadable) {
                        continue;
                    }
                }
                final String text = waiting.length == 0 ? "Nothing is waiting. Tap Share in Instagram or YouTube and choose Reel Researcher."
                        : waiting.length + (waiting.length == 1 ? " link is waiting:" : " links are waiting:") + "\n\n" + lines;
                runOnUiThread(new Runnable() {
                    @Override public void run() {
                        if (isDestroyed()) return;
                        status.setText(reached == Outbox.SENT ? "Connected to your PC."
                                : reached == Outbox.OFFLINE ? "Your PC is off or cannot be reached. Links are kept here and sent later."
                                : outbox.paired() ? "The connection code is no longer valid. Scan the code on your PC again."
                                : "Not connected yet. Open the Phone page on your PC and scan the code.");
                        list.setText(text);
                        send.setEnabled(true);
                    }
                });
            }
        }).start();
    }
}
