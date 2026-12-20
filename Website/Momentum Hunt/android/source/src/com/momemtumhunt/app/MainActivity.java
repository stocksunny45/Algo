package com.momemtumhunt.app;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.view.KeyEvent;
import android.webkit.CookieManager;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/** Momemtum Hunt: opens the website (momemtumhunt.com) full screen; its Login button leads to the dashboard
 *  (app.momemtumhunt.com), which stays logged in. Links to other places
 *  (phone calls, WhatsApp, email, other websites) open in the phone's own apps. */
public class MainActivity extends Activity {
    static final java.util.Set<String> HOSTS = new java.util.HashSet<>(java.util.Arrays.asList(
            "momemtumhunt.com", "www.momemtumhunt.com", "app.momemtumhunt.com"));
    static final String START = "https://momemtumhunt.com/";
    WebView web;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#050505"));
        setContentView(web);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setUserAgentString(s.getUserAgentString() + " MomemtumHuntApp/1.4");
        CookieManager.getInstance().setAcceptCookie(true);
        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                if ("https".equals(u.getScheme()) && HOSTS.contains(u.getHost())
                        && !u.getPath().endsWith(".apk")) return false;                  // stay in the app
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, u));                          // tel:, mailto:, wa.me, others
                } catch (ActivityNotFoundException e) { /* nothing on the phone can open it */ }
                return true;
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame()) {
                    v.loadDataWithBaseURL(null, "<html><head><meta name=viewport content='width=device-width,initial-scale=1'></head>"
                        + "<body style='background:#050505;color:#f4f4f5;font-family:sans-serif;text-align:center;padding-top:30vh'>"
                        + "<h2>No internet connection</h2><p style='color:#97a3c7'>Momemtum Hunt needs the internet for live P&amp;L.</p>"
                        + "<a href='" + START + "' style='display:inline-block;margin-top:14px;padding:12px 26px;border-radius:12px;"
                        + "background:linear-gradient(135deg,#ff6a3d,#ffb547);color:#fff;font-weight:bold;text-decoration:none'>Try again</a>"
                        + "</body></html>", "text/html", "utf-8", null);
                }
            }
        });
        if (saved != null) web.restoreState(saved); else web.loadUrl(START);
    }

    @Override protected void onSaveInstanceState(Bundle out) { super.onSaveInstanceState(out); web.saveState(out); }
    @Override protected void onPause() { super.onPause(); CookieManager.getInstance().flush(); }

    @Override
    public boolean onKeyDown(int code, KeyEvent ev) {
        if (code == KeyEvent.KEYCODE_BACK && web.canGoBack()) { web.goBack(); return true; }
        return super.onKeyDown(code, ev);
    }
}
