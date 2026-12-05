package org.greaterdiplomacy.gd5;

import android.app.Activity;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Iterator;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Sends the HTTP requests of data/platform.py's browser_fetch_text.
 *
 * From the WebView, a request needs the server's browser (CORS) permission,
 * and the game's https page cannot reach a plain http:// server. Sent here, an
 * LLM provider needs no browser permission, and a model server on this phone
 * can use http://localhost (see res/xml/network_security_config.xml).
 */
public final class AndroidHttp {
    private static final int CONNECT_TIMEOUT_MS = 30000;
    private final Activity activity;
    private final WebView game;
    private final ExecutorService workers = Executors.newCachedThreadPool();
    private final Map<String, HttpURLConnection> open = new ConcurrentHashMap<>();
    private volatile boolean closed;

    AndroidHttp(Activity activity, WebView game) {
        this.activity = activity;
        this.game = game;
    }

    /** Sends one request. The result goes to window.__gd5_http_done(key, json). */
    @JavascriptInterface
    public void request(String key, String method, String url, String headers, String body) {
        workers.execute(() -> report(key, send(key, method, url, headers, body)));
    }

    /** Stops a request that the game no longer waits for. */
    @JavascriptInterface
    public void abort(String key) {
        HttpURLConnection connection = open.remove(key);
        if (connection != null) connection.disconnect();
    }

    private JSONObject send(String key, String method, String url, String headers, String body) {
        HttpURLConnection connection = null;
        try {
            URL target = new URL(url);
            if (!"http".equals(target.getProtocol()) && !"https".equals(target.getProtocol())) {
                throw new IOException("Only http and https URLs are supported.");
            }
            connection = (HttpURLConnection) target.openConnection();
            open.put(key, connection);
            connection.setRequestMethod(method);
            connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
            // A model can take minutes to answer. The game stops a request with abort().
            connection.setReadTimeout(0);
            connection.setUseCaches(false);
            JSONObject fields = new JSONObject(headers);
            for (Iterator<String> names = fields.keys(); names.hasNext(); ) {
                String name = names.next();
                connection.setRequestProperty(name, fields.getString(name));
            }
            if (body != null) {
                byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
                connection.setDoOutput(true);
                connection.setFixedLengthStreamingMode(bytes.length);
                try (OutputStream output = connection.getOutputStream()) {
                    output.write(bytes);
                }
            }
            int status = connection.getResponseCode();
            InputStream stream = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
            return new JSONObject().put("status", status).put("text", stream == null ? "" : read(stream));
        } catch (IOException | JSONException error) {
            return failure(String.valueOf(error));
        } finally {
            open.remove(key);
            if (connection != null) connection.disconnect();
        }
    }

    private static String read(InputStream stream) throws IOException {
        try (InputStream input = stream) {
            ByteArrayOutputStream text = new ByteArrayOutputStream();
            byte[] buffer = new byte[16384];
            for (int count; (count = input.read(buffer)) != -1; ) text.write(buffer, 0, count);
            return new String(text.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    private static JSONObject failure(String message) {
        try {
            return new JSONObject().put("error", message);
        } catch (JSONException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private void report(String key, JSONObject result) {
        if (closed) return;
        String script = "window.__gd5_http_done && window.__gd5_http_done("
            + JSONObject.quote(key) + "," + JSONObject.quote(result.toString()) + ")";
        game.post(() -> {
            if (!activity.isDestroyed()) game.evaluateJavascript(script, null);
        });
    }

    void close() {
        closed = true;
        for (HttpURLConnection connection : open.values()) connection.disconnect();
        open.clear();
        workers.shutdownNow();
    }
}
