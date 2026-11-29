package com.github.taosync;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInstaller;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.util.Log;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.lang.ref.WeakReference;
import java.nio.charset.StandardCharsets;
import java.util.List;

/**
 * Installs a verified TaoSync update APK via Android's PackageInstaller Session API.
 *
 * Avoids FileProvider/AndroidX dependencies and works across API 21-35+.
 * When registered from the foreground PythonActivity (main process), install triggers
 * broadcast from :pythonservice are handled in the foreground Activity so Android 10-15
 * background activity launch (BAL) restrictions do not block the system installer dialog.
 */
public final class ApkInstaller {
    private static final String TAG = "TaoSyncApkInstaller";
    private static final String ACTION_TRIGGER_SUFFIX = ".ACTION_TRIGGER_APK_INSTALL";
    private static final String ACTION_RESULT_SUFFIX = ".ACTION_APK_INSTALL_RESULT.";
    private static final String EXTRA_APK_PATH = "apk_path";
    private static final String EXTRA_REQUEST_ID = "request_id";
    private static final String EXTRA_STATE_PATH = "state_path";
    private static final int COPY_BUFFER_BYTES = 64 * 1024;

    private static final Object LOCK = new Object();
    private static WeakReference<Activity> sActivityRef = null;
    private static BroadcastReceiver sTriggerReceiver = null;
    private static Context sTriggerReceiverCtx = null;
    private static BroadcastReceiver sActiveResultReceiver = null;
    private static Context sActiveResultReceiverCtx = null;

    private ApkInstaller() {
    }

    public static boolean canRequestPackageInstalls(Context context) {
        if (context == null) {
            return false;
        }
        if (Build.VERSION.SDK_INT >= 26) {
            try {
                return context.getPackageManager().canRequestPackageInstalls();
            } catch (Exception e) {
                Log.w(TAG, "canRequestPackageInstalls failed: " + e.getMessage());
                return false;
            }
        }
        return true;
    }

    public static boolean openUnknownSourcesSettings(Context context) {
        if (context == null || Build.VERSION.SDK_INT < 26) {
            return false;
        }
        try {
            Intent intent = new Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:" + context.getPackageName())
            );
            Context launchCtx = resolveLaunchContext(context);
            if (!(launchCtx instanceof Activity)) {
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            }
            launchCtx.startActivity(intent);
            return true;
        } catch (Exception e) {
            Log.e(TAG, "Failed to open unknown app sources settings: " + e.getMessage());
            return false;
        }
    }

    public static void registerMainActivityReceiver(Activity activity) {
        if (activity == null) {
            return;
        }
        final Context appCtx = activity.getApplicationContext();
        final String action = appCtx.getPackageName() + ACTION_TRIGGER_SUFFIX;
        synchronized (LOCK) {
            sActivityRef = new WeakReference<Activity>(activity);
            unregisterQuietly(sTriggerReceiverCtx, sTriggerReceiver);
            sTriggerReceiver = new BroadcastReceiver() {
                @Override
                public void onReceive(Context rCtx, Intent intent) {
                    if (intent == null || !action.equals(intent.getAction())) {
                        return;
                    }
                    final String apkPath = intent.getStringExtra(EXTRA_APK_PATH);
                    final String requestId = intent.getStringExtra(EXTRA_REQUEST_ID);
                    final String statePath = intent.getStringExtra(EXTRA_STATE_PATH);
                    if (isEmpty(apkPath) || isEmpty(requestId) || isEmpty(statePath)) {
                        return;
                    }
                    final Activity currentActivity = getLiveActivity();
                    if (currentActivity == null) {
                        return;
                    }
                    if (!isSafeUpdateFile(appCtx, new File(apkPath))
                            || !isSafeUpdateFile(appCtx, new File(statePath))) {
                        Log.w(TAG, "Rejected unsafe update path in trigger broadcast");
                        return;
                    }
                    writeState(statePath, requestId, "accepted", "");
                    Thread worker = new Thread(new Runnable() {
                        @Override
                        public void run() {
                            installApk(currentActivity, apkPath, requestId, statePath);
                        }
                    }, "taosync-apk-install");
                    worker.setDaemon(true);
                    worker.start();
                }
            };
            sTriggerReceiverCtx = appCtx;
            registerReceiverCompat(appCtx, sTriggerReceiver, new IntentFilter(action));
        }
    }

    public static void requestInstallFromService(
            Context serviceContext,
            String apkPath,
            String requestId,
            String statePath
    ) {
        if (serviceContext == null || isEmpty(apkPath) || isEmpty(requestId) || isEmpty(statePath)) {
            return;
        }
        Intent trigger = new Intent(serviceContext.getPackageName() + ACTION_TRIGGER_SUFFIX);
        trigger.setPackage(serviceContext.getPackageName());
        trigger.putExtra(EXTRA_APK_PATH, apkPath);
        trigger.putExtra(EXTRA_REQUEST_ID, requestId);
        trigger.putExtra(EXTRA_STATE_PATH, statePath);
        serviceContext.sendBroadcast(trigger);
    }

    public static String installApk(
            final Context context,
            final String apkPath,
            final String requestId,
            final String statePath
    ) {
        if (context == null || isEmpty(apkPath) || isEmpty(requestId) || isEmpty(statePath)) {
            return "failed";
        }
        final Context appCtx = context.getApplicationContext();
        final File apkFile = new File(apkPath);
        final File stateFile = new File(statePath);
        if (!isSafeUpdateFile(appCtx, apkFile) || !isSafeUpdateFile(appCtx, stateFile)) {
            Log.e(TAG, "Refused APK path outside update directory");
            return "failed";
        }
        if (!apkFile.isFile() || apkFile.length() <= 0L) {
            writeState(statePath, requestId, "failed", "APK file is missing or empty");
            return "failed";
        }
        if (!canRequestPackageInstalls(context)) {
            writeState(statePath, requestId, "permission_required", "");
            openUnknownSourcesSettings(context);
            return "permission_required";
        }

        PackageInstaller packageInstaller = appCtx.getPackageManager().getPackageInstaller();
        abandonInactiveSessions(packageInstaller);

        final String resultAction = appCtx.getPackageName() + ACTION_RESULT_SUFFIX + requestId;
        final BroadcastReceiver resultReceiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context rCtx, Intent intent) {
                if (intent == null || !resultAction.equals(intent.getAction())) {
                    return;
                }
                int status = intent.getIntExtra(
                    PackageInstaller.EXTRA_STATUS,
                    PackageInstaller.STATUS_FAILURE
                );
                String statusMsg = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
                if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                    Intent confirmIntent = getConfirmIntent(intent);
                    if (confirmIntent == null) {
                        writeState(statePath, requestId, "failed", "Missing installer confirmation intent");
                        clearActiveResultReceiver(this);
                        return;
                    }
                    try {
                        Context launchCtx = resolveLaunchContext(context);
                        if (!(launchCtx instanceof Activity)) {
                            confirmIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        }
                        launchCtx.startActivity(confirmIntent);
                        writeState(statePath, requestId, "prompted", "");
                    } catch (Exception e) {
                        Log.e(TAG, "Failed to start installer confirmation UI: " + e.getMessage());
                        writeState(
                            statePath,
                            requestId,
                            "background_blocked",
                            e.getMessage() != null ? e.getMessage() : ""
                        );
                        clearActiveResultReceiver(this);
                    }
                } else if (status == PackageInstaller.STATUS_SUCCESS) {
                    writeState(statePath, requestId, "installed", "");
                    clearActiveResultReceiver(this);
                } else if (status == PackageInstaller.STATUS_FAILURE_ABORTED) {
                    writeState(
                        statePath,
                        requestId,
                        "install_cancelled",
                        statusMsg != null ? statusMsg : ""
                    );
                    clearActiveResultReceiver(this);
                } else {
                    String detail = (statusMsg != null && !statusMsg.isEmpty())
                        ? statusMsg
                        : ("status=" + status);
                    writeState(statePath, requestId, "failed", detail);
                    clearActiveResultReceiver(this);
                }
            }
        };

        synchronized (LOCK) {
            unregisterQuietly(sActiveResultReceiverCtx, sActiveResultReceiver);
            sActiveResultReceiver = resultReceiver;
            sActiveResultReceiverCtx = appCtx;
            registerReceiverCompat(appCtx, resultReceiver, new IntentFilter(resultAction));
        }

        PackageInstaller.Session session = null;
        boolean committed = false;
        try {
            PackageInstaller.SessionParams params =
                new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            params.setAppPackageName(appCtx.getPackageName());
            params.setSize(apkFile.length());

            int sessionId = packageInstaller.createSession(params);
            session = packageInstaller.openSession(sessionId);

            try (FileInputStream in = new FileInputStream(apkFile);
                 OutputStream out = session.openWrite("base.apk", 0L, apkFile.length())) {
                byte[] buffer = new byte[COPY_BUFFER_BYTES];
                int read;
                while ((read = in.read(buffer)) != -1) {
                    out.write(buffer, 0, read);
                }
                session.fsync(out);
            }

            Intent callbackIntent = new Intent(resultAction);
            callbackIntent.setPackage(appCtx.getPackageName());
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 31) {
                flags |= PendingIntent.FLAG_MUTABLE;
            }
            PendingIntent pendingIntent = PendingIntent.getBroadcast(
                appCtx,
                sessionId,
                callbackIntent,
                flags
            );
            session.commit(pendingIntent.getIntentSender());
            committed = true;
            return "committed";
        } catch (Exception e) {
            Log.e(TAG, "PackageInstaller session failed: " + e.getMessage(), e);
            if (session != null && !committed) {
                try {
                    session.abandon();
                } catch (Exception ignored) {
                }
            }
            clearActiveResultReceiver(resultReceiver);
            writeState(
                statePath,
                requestId,
                "failed",
                e.getMessage() != null ? e.getMessage() : e.getClass().getSimpleName()
            );
            return "failed";
        } finally {
            if (session != null) {
                try {
                    session.close();
                } catch (Exception ignored) {
                }
            }
        }
    }

    private static Intent getConfirmIntent(Intent intent) {
        if (Build.VERSION.SDK_INT >= 33) {
            return intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent.class);
        }
        @SuppressWarnings("deprecation")
        Intent legacy = intent.getParcelableExtra(Intent.EXTRA_INTENT);
        return legacy;
    }

    private static Activity getLiveActivity() {
        Activity act = sActivityRef != null ? sActivityRef.get() : null;
        if (act == null || act.isFinishing()) {
            return null;
        }
        if (Build.VERSION.SDK_INT >= 17 && act.isDestroyed()) {
            return null;
        }
        return act;
    }

    private static Context resolveLaunchContext(Context fallback) {
        if (fallback instanceof Activity) {
            Activity act = (Activity) fallback;
            if (!act.isFinishing() && (Build.VERSION.SDK_INT < 17 || !act.isDestroyed())) {
                return act;
            }
        }
        Activity registered = getLiveActivity();
        if (registered != null) {
            return registered;
        }
        return fallback.getApplicationContext();
    }

    private static void registerReceiverCompat(
            Context ctx,
            BroadcastReceiver receiver,
            IntentFilter filter
    ) {
        if (Build.VERSION.SDK_INT >= 33) {
            ctx.registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED);
        } else {
            ctx.registerReceiver(receiver, filter);
        }
    }

    private static void unregisterQuietly(Context ctx, BroadcastReceiver receiver) {
        if (ctx == null || receiver == null) {
            return;
        }
        try {
            ctx.unregisterReceiver(receiver);
        } catch (Exception ignored) {
        }
    }

    private static void clearActiveResultReceiver(BroadcastReceiver receiver) {
        synchronized (LOCK) {
            if (sActiveResultReceiver == receiver) {
                unregisterQuietly(sActiveResultReceiverCtx, sActiveResultReceiver);
                sActiveResultReceiver = null;
                sActiveResultReceiverCtx = null;
            }
        }
    }

    private static void abandonInactiveSessions(PackageInstaller installer) {
        try {
            List<PackageInstaller.SessionInfo> sessions = installer.getMySessions();
            if (sessions == null) {
                return;
            }
            for (PackageInstaller.SessionInfo info : sessions) {
                if (info != null && !info.isActive()) {
                    try {
                        installer.abandonSession(info.getSessionId());
                    } catch (Exception ignored) {
                    }
                }
            }
        } catch (Exception ignored) {
        }
    }

    private static boolean isSafeUpdateFile(Context appCtx, File target) {
        if (appCtx == null || target == null) {
            return false;
        }
        try {
            File baseDir = new File(new File(appCtx.getFilesDir(), "data"), "update");
            String baseCanonical = baseDir.getCanonicalPath();
            String targetCanonical = target.getCanonicalPath();
            if (!baseCanonical.endsWith(File.separator)) {
                baseCanonical = baseCanonical + File.separator;
            }
            return targetCanonical.startsWith(baseCanonical);
        } catch (IOException e) {
            return false;
        }
    }

    private static void writeState(String statePath, String requestId, String status, String message) {
        if (isEmpty(statePath)) {
            return;
        }
        File target = new File(statePath);
        File parent = target.getParentFile();
        if (parent != null && !parent.exists()) {
            parent.mkdirs();
        }
        String payload = "{\"id\":\"" + escapeJson(requestId)
            + "\",\"status\":\"" + escapeJson(status)
            + "\",\"message\":\"" + escapeJson(message) + "\"}";
        File tmp = new File(statePath + ".tmp");
        try (FileOutputStream out = new FileOutputStream(tmp)) {
            out.write(payload.getBytes(StandardCharsets.UTF_8));
            out.getFD().sync();
        } catch (IOException e) {
            Log.e(TAG, "Failed to write install state: " + e.getMessage());
            tmp.delete();
            return;
        }
        if (!tmp.renameTo(target)) {
            try (FileOutputStream out = new FileOutputStream(target)) {
                out.write(payload.getBytes(StandardCharsets.UTF_8));
                out.getFD().sync();
            } catch (IOException e) {
                Log.e(TAG, "Failed to replace install state: " + e.getMessage());
            } finally {
                tmp.delete();
            }
        }
    }

    private static String escapeJson(String value) {
        if (value == null) {
            return "";
        }
        StringBuilder sb = new StringBuilder(value.length());
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '\\':
                    sb.append("\\\\");
                    break;
                case '"':
                    sb.append("\\\"");
                    break;
                case '\n':
                    sb.append("\\n");
                    break;
                case '\r':
                    sb.append("\\r");
                    break;
                case '\t':
                    sb.append("\\t");
                    break;
                default:
                    if (c < 0x20) {
                        sb.append(String.format("\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
                    break;
            }
        }
        return sb.toString();
    }

    private static boolean isEmpty(String s) {
        return s == null || s.trim().isEmpty();
    }
}
