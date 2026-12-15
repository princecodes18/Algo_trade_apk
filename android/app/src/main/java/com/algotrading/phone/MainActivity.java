package com.algotrading.phone;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.TextView;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

/** The app's pages in a WebView, served by the Flask app running inside this process. */
public class MainActivity extends Activity {
    // Fixed, because the WebView keeps chart settings and drawings per address.
    private static final int PORT = 5123;
    private static final String HOME = "http://127.0.0.1:" + PORT + "/";
    private static final int PICK_IMAGES = 1;

    private WebView web;
    private ValueCallback<Uri[]> picked;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        web = new WebView(this);
        TextView status = new TextView(this);
        status.setText("Starting…");
        status.setTextColor(Color.LTGRAY);
        status.setGravity(Gravity.CENTER);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(14, 14, 16));
        web.setBackgroundColor(Color.TRANSPARENT);
        root.addView(web);
        root.addView(status);
        root.setOnApplyWindowInsetsListener(this::keepClearOfSystemBars);
        setContentView(root);

        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return openOutside(request.getUrl());
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                status.setVisibility(View.GONE);
            }
        });
        web.setWebChromeClient(new WebChromeClient() { // also shows the pages' confirm() boxes
            @Override
            public boolean onShowFileChooser(
                    WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                return chooseImages(callback, params);
            }
        });

        new Thread(() -> {
            try {
                if (!Python.isStarted()) {
                    Python.start(new AndroidPlatform(getApplicationContext()));
                }
                String key = Python.getInstance().getModule("android_main")
                        .callAttr("start", getFilesDir().getAbsolutePath(), PORT).toString();
                runOnUiThread(() -> CookieManager.getInstance().setCookie(
                        HOME, "app_key=" + key + "; HttpOnly; SameSite=Strict",
                        done -> web.loadUrl(HOME)));
            } catch (Throwable e) { // shown on screen: there is no console on a phone
                Log.e("AlgoTrading", "start failed", e);
                runOnUiThread(() -> status.setText("Could not start: " + e.getMessage()));
            }
        }).start();
    }

    /** Our own pages stay here; every other web link opens in the phone's browser. */
    private boolean openOutside(Uri url) {
        if (url.toString().startsWith(HOME)) {
            return false;
        }
        if ("https".equals(url.getScheme()) || "http".equals(url.getScheme())) {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, url));
            } catch (ActivityNotFoundException e) {
                Log.w("AlgoTrading", "no browser for a link", e);
            }
        }
        return true;
    }

    /** Journal screenshots. */
    private boolean chooseImages(
            ValueCallback<Uri[]> callback, WebChromeClient.FileChooserParams params) {
        if (picked != null) {
            picked.onReceiveValue(null);
        }
        picked = callback;
        Intent intent = new Intent(Intent.ACTION_GET_CONTENT)
                .addCategory(Intent.CATEGORY_OPENABLE)
                .setType("image/*")
                .putExtra(Intent.EXTRA_ALLOW_MULTIPLE,
                        params.getMode() == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE);
        try {
            startActivityForResult(intent, PICK_IMAGES);
        } catch (ActivityNotFoundException e) {
            picked = null;
            return false;
        }
        return true;
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request != PICK_IMAGES || picked == null) {
            return;
        }
        Uri[] uris = null;
        if (result == RESULT_OK && data != null) {
            ClipData many = data.getClipData();
            if (many != null) {
                uris = new Uri[many.getItemCount()];
                for (int i = 0; i < uris.length; i++) {
                    uris[i] = many.getItemAt(i).getUri();
                }
            } else if (data.getData() != null) {
                uris = new Uri[] {data.getData()};
            }
        }
        picked.onReceiveValue(uris);
        picked = null;
    }

    /** Android 15+ draws apps behind the status bar, navigation bar and keyboard. */
    private WindowInsets keepClearOfSystemBars(View view, WindowInsets insets) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            return insets;
        }
        Insets bars = insets.getInsets(WindowInsets.Type.systemBars()
                | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
        view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
        return WindowInsets.CONSUMED;
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) {
            web.goBack();
        } else {
            moveTaskToBack(true); // keep the pages and their state for next time
        }
    }
}
