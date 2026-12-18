package io.github.dhruvpurohitvit.sovereign;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.CookieManager;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import org.json.JSONArray;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Sovereign AI for Android.
 *
 * The app is a window onto a host's Sovereign server: the first screen asks for
 * the invite link (or the server address), then the host's own web app runs
 * full screen. Everything the AI does happens on the host's laptop; this app
 * only adds what a browser tab lacks: a home-screen icon, the camera, file
 * downloads, opening invite links shared from other apps, and remembering the
 * server.
 */
public class MainActivity extends Activity {
    private static final int FILE_REQUEST = 1;
    private static final String CONNECT_PAGE = "file:///android_asset/connect.html";
    private static final String CAPTURE_AUTHORITY = "io.github.dhruvpurohitvit.sovereign.captures";
    private static final Pattern URL_IN_TEXT = Pattern.compile("https?://[^\\s]+");

    private WebView web;
    private SharedPreferences prefs;
    private ValueCallback<Uri[]> pendingFiles;
    private Uri cameraOutput;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences("sovereign", MODE_PRIVATE);
        CaptureProvider.deleteOldCaptures(this);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#091411"));
        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#091411"));
        root.addView(web, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));
        setContentView(root);
        fitSystemBars(root);

        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setUserAgentString(settings.getUserAgentString() + " SovereignApp/1.0");
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);

        web.setWebViewClient(new Client());
        web.setWebChromeClient(new Chrome());
        web.setDownloadListener((url, userAgent, disposition, mimeType, length) ->
                download(url, userAgent, disposition, mimeType));

        if (savedInstanceState != null) {
            web.restoreState(savedInstanceState);
        } else if (!handleIntent(getIntent())) {
            openStart();
        }
    }

    /** Android 11+: draw behind the bars ourselves and pad for them and the keyboard. */
    private void fitSystemBars(View root) {
        if (Build.VERSION.SDK_INT < 30) {
            return; // the system already lays the window out between the bars
        }
        getWindow().setDecorFitsSystemWindows(false);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return WindowInsets.CONSUMED;
        });
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIntent(intent);
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        web.saveState(outState);
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    // ------------------------------------------------------------ navigation

    private void openStart() {
        String server = prefs.getString("server", null);
        if (server != null) {
            web.loadUrl(server);
        } else {
            showConnect(null);
        }
    }

    private void showConnect(String error) {
        String fragment = "servers=" + Uri.encode(prefs.getString("servers", "[]"));
        if (error != null) {
            fragment += "&error=" + Uri.encode(error);
        }
        web.loadUrl(CONNECT_PAGE + "#" + fragment);
    }

    /** An invite link shared to the app, or "Open in the app" on an invite page. */
    private boolean handleIntent(Intent intent) {
        if (intent == null) {
            return false;
        }
        if (Intent.ACTION_VIEW.equals(intent.getAction()) && intent.getData() != null
                && "sovereign".equals(intent.getData().getScheme())) {
            String url = intent.getData().getQueryParameter("url");
            return url != null && connectTo(url);
        }
        if (Intent.ACTION_SEND.equals(intent.getAction())) {
            String text = intent.getStringExtra(Intent.EXTRA_TEXT);
            Matcher match = URL_IN_TEXT.matcher(text == null ? "" : text);
            if (match.find()) {
                return connectTo(match.group());
            }
            Toast.makeText(this, "No link found in what was shared", Toast.LENGTH_LONG).show();
        }
        return false;
    }

    /** Remember the server (scheme://host:port) and open the given address on it. */
    private boolean connectTo(String address) {
        Uri uri = Uri.parse(address.trim());
        String scheme = uri.getScheme();
        if (uri.getHost() == null || !("http".equals(scheme) || "https".equals(scheme))) {
            Toast.makeText(this, "That is not a server address", Toast.LENGTH_LONG).show();
            return false;
        }
        String server = origin(uri);
        prefs.edit().putString("server", server).putString("servers", rememberServer(server)).apply();
        web.clearHistory();
        web.loadUrl(uri.toString());
        return true;
    }

    private String rememberServer(String server) {
        JSONArray updated = new JSONArray();
        updated.put(server);
        try {
            JSONArray old = new JSONArray(prefs.getString("servers", "[]"));
            for (int i = 0; i < old.length() && updated.length() < 5; i++) {
                if (!server.equals(old.optString(i))) {
                    updated.put(old.optString(i));
                }
            }
        } catch (org.json.JSONException ignored) {
            // start a fresh list
        }
        return updated.toString();
    }

    private void forgetServer(String server) {
        JSONArray kept = new JSONArray();
        try {
            JSONArray old = new JSONArray(prefs.getString("servers", "[]"));
            for (int i = 0; i < old.length(); i++) {
                if (!old.optString(i).equals(server)) {
                    kept.put(old.optString(i));
                }
            }
        } catch (org.json.JSONException ignored) {
            // nothing to keep
        }
        SharedPreferences.Editor editor = prefs.edit().putString("servers", kept.toString());
        if (server.equals(prefs.getString("server", null))) {
            editor.remove("server");
        }
        editor.apply();
        showConnect(null);
    }

    private static String origin(Uri uri) {
        String origin = uri.getScheme() + "://" + uri.getHost();
        return uri.getPort() > 0 ? origin + ":" + uri.getPort() : origin;
    }

    private boolean isCurrentServer(Uri uri) {
        String server = prefs.getString("server", null);
        return server != null && uri.getHost() != null && origin(uri).equals(server);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) {
            web.goBack();
            return;
        }
        String current = web.getUrl();
        if (current != null && current.startsWith(CONNECT_PAGE)) {
            super.onBackPressed();
            return;
        }
        new AlertDialog.Builder(this)
                .setTitle("Sovereign AI")
                .setItems(new CharSequence[]{"Switch server", "Close the app"}, (dialog, which) -> {
                    if (which == 0) {
                        showConnect(null);
                    } else {
                        finish();
                    }
                })
                .show();
    }

    private class Client extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            String scheme = uri.getScheme() == null ? "" : uri.getScheme();
            if (scheme.equals("sovereign-app")) { // from connect.html
                String url = uri.getQueryParameter("url");
                if ("connect".equals(uri.getHost()) && url != null) {
                    connectTo(url);
                } else if ("forget".equals(uri.getHost()) && url != null) {
                    forgetServer(url);
                }
                return true;
            }
            if ((scheme.equals("http") || scheme.equals("https")) && isCurrentServer(uri)) {
                return false; // the host's own pages stay in the app
            }
            try { // anything else (other sites, mail, maps) opens in its own app
                startActivity(new Intent(Intent.ACTION_VIEW, uri));
            } catch (ActivityNotFoundException ignored) {
                Toast.makeText(MainActivity.this, "No app can open this link", Toast.LENGTH_SHORT).show();
            }
            return true;
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (request.isForMainFrame() && !request.getUrl().toString().startsWith("file:")) {
                String server = prefs.getString("server", "the server");
                showConnect("Can't reach " + server + ". Is the host's laptop on and Sovereign running?");
            }
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            CookieManager.getInstance().flush();
        }
    }

    // --------------------------------------------------------- photos & files

    private class Chrome extends WebChromeClient {
        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
            if (pendingFiles != null) {
                pendingFiles.onReceiveValue(null);
            }
            pendingFiles = callback;
            cameraOutput = null;
            Intent intent = params.isCaptureEnabled() ? cameraIntent() : null;
            if (intent == null) {
                intent = params.createIntent();
            }
            try {
                startActivityForResult(intent, FILE_REQUEST);
            } catch (ActivityNotFoundException error) {
                pendingFiles = null;
                cameraOutput = null;
                callback.onReceiveValue(null);
                Toast.makeText(MainActivity.this, "No app found to pick a file", Toast.LENGTH_SHORT).show();
            }
            return true;
        }
    }

    /** A full-size photo from the camera app, saved where only this app can read it. */
    private Intent cameraIntent() {
        cameraOutput = Uri.parse("content://" + CAPTURE_AUTHORITY + "/photo-" + System.currentTimeMillis() + ".jpg");
        Intent intent = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
        intent.putExtra(MediaStore.EXTRA_OUTPUT, cameraOutput);
        intent.setClipData(ClipData.newRawUri("photo", cameraOutput));
        intent.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_READ_URI_PERMISSION);
        if (intent.resolveActivity(getPackageManager()) == null) {
            cameraOutput = null;
            return null;
        }
        return intent;
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != FILE_REQUEST || pendingFiles == null) {
            return;
        }
        Uri[] result = null;
        if (resultCode == RESULT_OK) {
            if (cameraOutput != null) {
                result = new Uri[]{cameraOutput};
            } else {
                result = WebChromeClient.FileChooserParams.parseResult(resultCode, data);
            }
        }
        pendingFiles.onReceiveValue(result);
        pendingFiles = null;
        cameraOutput = null;
    }

    /** Generated Word/PowerPoint/CSV files go to Downloads, signed in as the current user. */
    private void download(String url, String userAgent, String disposition, String mimeType) {
        if (!url.startsWith("http")) {
            Toast.makeText(this, "This file can't be downloaded here", Toast.LENGTH_SHORT).show();
            return;
        }
        String name = URLUtil.guessFileName(url, disposition, mimeType);
        DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url))
                .setTitle(name)
                .setMimeType(mimeType)
                .addRequestHeader("User-Agent", userAgent)
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
        String cookies = CookieManager.getInstance().getCookie(url);
        if (cookies != null) {
            request.addRequestHeader("Cookie", cookies);
        }
        DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
        manager.enqueue(request);
        Toast.makeText(this, "Downloading " + name, Toast.LENGTH_SHORT).show();
    }
}
