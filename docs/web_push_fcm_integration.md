# Web Push Notifications (FCM) — React Frontend & Backend Integration Guide

This guide documents the **Web Push (Desktop/Laptop Browsers: Chrome, Edge, Firefox, etc.)** extension built on top of the existing Insight Firebase Cloud Messaging (FCM) backend.

- **Reuses** the existing Firebase project, service account OAuth2 authentication, `send_fcm_notification()`, `NotificationHistory`, and mobile push pipeline.
- **Mobile tokens (`User.fcm_token` + `/api/auth/fcm-token/`)** remain untouched.
- **Browser tokens** are stored separately in `WebFCMToken` so each user can receive notifications simultaneously on mobile **and** multiple desktop browsers, with **only one** `NotificationHistory` record per notification.

---

## 1. Firebase Console Setup (One-Time, Same Firebase Project)

1. Open your **existing Firebase project** in [Firebase Console](https://console.firebase.google.com/).
2. Go to **Project Settings → General → Your apps**:
   - If a Web app (`</>`) does not exist yet, click **Add app → Web (`</>`)**, give it a name (e.g., `Insight Web Portal`), and copy the `firebaseConfig` object (`apiKey`, `authDomain`, `projectId`, `storageBucket`, `messagingSenderId`, `appId`).
3. Go to **Project Settings → Cloud Messaging → Web configuration → Web Push certificates**:
   - Click **Generate key pair** (or copy your existing key pair).
   - Copy the **Key pair** value — this is your **VAPID key** (`VITE_FIREBASE_VAPID_KEY`).

---

## 2. Backend Configuration & API Endpoints

### Environment Variables (Django `.env`)

```env
# Existing Firebase backend credentials (unchanged)
FIREBASE_SERVICE_ACCOUNT_PATH=...
# or FIREBASE_CREDENTIALS_JSON=...

# Frontend origin used to build HTTPS click links in FCM `webpush.fcm_options.link`
# (For local http://localhost:5173, backend omits fcm_options.link automatically so FCM HTTP v1 does not reject HTTP links; the service worker still navigates using `data.route`.)
FRONTEND_BASE_URL=https://crm.insightinstitute.co

# Optional: HTTPS icon & badge shown in desktop browser push popups
FIREBASE_WEB_ICON_URL=https://insightsinstitutes.blob.core.windows.net/media/IIPS_logo.png
FIREBASE_WEB_BADGE_URL=
```

Run the migration on the backend:

```bash
python manage.py migrate auth_user
```

### Web FCM Token API Endpoints

All endpoints require `Authorization: Bearer <access_token>` and are bypassed from RBAC `canDelete` restrictions so every role (including students, parents, faculty, and counsellors) can register and unregister their own browser tokens.

| Method | Endpoint | Purpose | Request Body / Query |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/auth/fcm-token/web/` | List current user's active browser tokens | — |
| `POST` | `/api/auth/fcm-token/web/` | Register or refresh a browser FCM token | `{ "token": "<fcm_web_token>", "browser": "Chrome", "device_name": "Chrome on Windows" }` (`fcm_token` also accepted) |
| `DELETE` | `/api/auth/fcm-token/web/` | Unregister a browser token (e.g. on logout) | Query `?token=<fcm_web_token>` or JSON body `{ "token": "<fcm_web_token>" }` (or `all=true` to clear all browsers) |
| `POST` | `/api/auth/fcm-token/web/unregister/` | Convenience POST unregister (safe behind proxies that drop `DELETE` bodies) | `{ "token": "<fcm_web_token>" }` (or `{ "all": true }`) |
| `POST` | `/api/auth/logout/` | Unified logout — unregisters browser FCM token (or mobile token when `platform: "mobile"`) so notifications stop immediately after logout | `{ "token": "<fcm_web_token>" }` (or `{}` / `{ "all_web": true }` / `{ "platform": "mobile" }`) |
| `POST` | `/api/auth/test-notification/` | Trigger a test push (works for mobile, web-only, or both) | `{ "title": "Test", "body": "Hello from Insight!" }` |

> Existing mobile endpoint `/api/auth/fcm-token/` (`GET` / `POST` / `DELETE`) is **unchanged**.

---

## 3. React Frontend Integration (Vite + React)

### Step 3.1: Install Firebase Web SDK

```bash
npm install firebase
```

### Step 3.2: Add Frontend Environment Variables (`.env`)

```env
VITE_API_BASE_URL=http://localhost:8000
VITE_FIREBASE_API_KEY=your_api_key
VITE_FIREBASE_AUTH_DOMAIN=your_project.firebaseapp.com
VITE_FIREBASE_PROJECT_ID=your_project_id
VITE_FIREBASE_STORAGE_BUCKET=your_project.appspot.com
VITE_FIREBASE_MESSAGING_SENDER_ID=your_sender_id
VITE_FIREBASE_APP_ID=your_app_id
VITE_FIREBASE_VAPID_KEY=your_web_push_vapid_key
```

> Note: Browser Push API requires **HTTPS** in production, or **`http://localhost`** during local development. Plain `http://192.168.x.x` LAN IPs do not allow Service Workers.

### Step 3.3: Create `src/firebase.js`

```js
// src/firebase.js
import { initializeApp, getApps } from "firebase/app";
import { getMessaging, isSupported } from "firebase/messaging";

export const firebaseConfig = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID,
  storageBucket: import.meta.env.VITE_FIREBASE_STORAGE_BUCKET,
  messagingSenderId: import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID,
  appId: import.meta.env.VITE_FIREBASE_APP_ID,
};

export const FIREBASE_VAPID_KEY = import.meta.env.VITE_FIREBASE_VAPID_KEY;

const app = getApps().length ? getApps()[0] : initializeApp(firebaseConfig);

let messagingPromise = null;

/**
 * Lazily returns a Firebase Messaging instance if the current browser supports
 * Service Workers + Push API (gracefully returns null in unsupported browsers / HTTP non-localhost).
 */
export async function getFirebaseMessaging() {
  if (!messagingPromise) {
    messagingPromise = isSupported()
      .then((supported) => (supported ? getMessaging(app) : null))
      .catch(() => null);
  }
  return messagingPromise;
}

export default app;
```

### Step 3.4: Create `public/firebase-messaging-sw.js` (Background Notifications)

Place this file at **`public/firebase-messaging-sw.js`** so it is served at the origin root (`/firebase-messaging-sw.js`).

> **Important:** Service workers in `public/` cannot read `import.meta.env`. Replace the `firebaseConfig` values below with your Firebase Web App config (these are public client identifiers, not secrets), or generate this file at build time via a Vite plugin.

```js
// public/firebase-messaging-sw.js
/* eslint-disable no-undef */
importScripts("https://www.gstatic.com/firebasejs/10.14.1/firebase-app-compat.js");
importScripts("https://www.gstatic.com/firebasejs/10.14.1/firebase-messaging-compat.js");

firebase.initializeApp({
  apiKey: "REPLACE_WITH_VITE_FIREBASE_API_KEY",
  authDomain: "REPLACE_WITH_VITE_FIREBASE_AUTH_DOMAIN",
  projectId: "REPLACE_WITH_VITE_FIREBASE_PROJECT_ID",
  storageBucket: "REPLACE_WITH_VITE_FIREBASE_STORAGE_BUCKET",
  messagingSenderId: "REPLACE_WITH_VITE_FIREBASE_MESSAGING_SENDER_ID",
  appId: "REPLACE_WITH_VITE_FIREBASE_APP_ID",
});

const messaging = firebase.messaging();

/**
 * Background message handler:
 * Because the Django backend sends a `notification` + `webpush.notification` payload,
 * Firebase's SW automatically displays the OS notification when the tab is in the background.
 * Only call `showNotification` here for data-only messages to prevent duplicate popups.
 */
messaging.onBackgroundMessage((payload) => {
  if (payload.notification) {
    return;
  }

  const title = payload.data?.title || "Insight Institute";
  const body = payload.data?.body || "";
  const route = payload.data?.route || "/";

  self.registration.showNotification(title, {
    body,
    icon: payload.data?.icon || "/logo192.png",
    badge: payload.data?.badge || "/favicon.ico",
    data: {
      ...(payload.data || {}),
      route,
    },
  });
});

/**
 * Click handler (WhatsApp Web / Teams style):
 * Focuses an existing Insight portal tab and navigates it to `data.route`,
 * or opens a new window if no tab is currently open.
 */
self.addEventListener("notificationclick", (event) => {
  event.notification.close();

  const rawData = event.notification.data || {};
  const fcmData = rawData.FCM_MSG?.data || rawData;
  const route =
    typeof fcmData.route === "string" && fcmData.route.startsWith("/")
      ? fcmData.route
      : "/";

  const targetUrl = new URL(route, self.location.origin).href;

  event.waitUntil(
    clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((windowClients) => {
        for (const client of windowClients) {
          if (client.url.startsWith(self.location.origin) && "focus" in client) {
            client.focus();
            if ("navigate" in client && route !== "/") {
              return client.navigate(targetUrl);
            }
            return client;
          }
        }
        if (clients.openWindow) {
          return clients.openWindow(targetUrl);
        }
        return undefined;
      })
  );
});
```

### Step 3.5: Create `src/services/webPushService.js` (Permission, Token, Register/Unregister)

```js
// src/services/webPushService.js
import { getToken, deleteToken, onMessage } from "firebase/messaging";
import { getFirebaseMessaging, FIREBASE_VAPID_KEY } from "../firebase";

const WEB_FCM_STORAGE_KEY = "insight_web_fcm_token";

function detectBrowserName() {
  const ua = navigator.userAgent;
  if (ua.includes("Edg/")) return "Edge";
  if (ua.includes("Chrome/")) return "Chrome";
  if (ua.includes("Firefox/")) return "Firefox";
  if (ua.includes("Safari/")) return "Safari";
  return "Browser";
}

function detectDeviceLabel() {
  const browser = detectBrowserName();
  const platform = navigator.userAgentData?.platform || navigator.platform || "Desktop";
  return `${browser} on ${platform}`;
}

/**
 * Request browser notification permission, register `/firebase-messaging-sw.js`,
 * obtain the FCM web token, and register it with the Django backend.
 *
 * @param {object} options
 * @param {string} options.accessToken - JWT Bearer access token
 * @param {string} [options.apiBaseUrl] - Django API base URL
 * @param {boolean} [options.promptIfDefault=true] - Set false on silent app boot to avoid unprompted permission popups
 */
export async function registerWebPushNotifications({
  accessToken,
  apiBaseUrl = import.meta.env.VITE_API_BASE_URL || "",
  promptIfDefault = true,
}) {
  if (!accessToken || typeof window === "undefined" || !("Notification" in window)) {
    return { registered: false, reason: "unsupported_or_unauthenticated" };
  }

  const messaging = await getFirebaseMessaging();
  if (!messaging || !FIREBASE_VAPID_KEY) {
    return { registered: false, reason: "messaging_unavailable" };
  }

  let permission = Notification.permission;
  if (permission === "default" && promptIfDefault) {
    permission = await Notification.requestPermission();
  }
  if (permission !== "granted") {
    return { registered: false, reason: `permission_${permission}` };
  }

  const registration = await navigator.serviceWorker.register("/firebase-messaging-sw.js");
  await navigator.serviceWorker.ready;

  const token = await getToken(messaging, {
    vapidKey: FIREBASE_VAPID_KEY,
    serviceWorkerRegistration: registration,
  });

  if (!token) {
    return { registered: false, reason: "empty_token" };
  }

  const res = await fetch(`${apiBaseUrl.replace(/\/$/, "")}/api/auth/fcm-token/web/`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${accessToken}`,
    },
    body: JSON.stringify({
      token,
      browser: detectBrowserName(),
      device_name: detectDeviceLabel(),
    }),
  });

  if (!res.ok) {
    throw new Error(`Failed to register web FCM token (${res.status})`);
  }

  localStorage.setItem(WEB_FCM_STORAGE_KEY, token);
  return { registered: true, token };
}

/**
 * Unregister the current browser's FCM token from Django (call BEFORE clearing JWT on logout).
 * Leaves the user's mobile FCM token and other browsers intact.
 */
export async function unregisterWebPushNotifications({
  accessToken,
  apiBaseUrl = import.meta.env.VITE_API_BASE_URL || "",
  revokeLocalToken = false,
}) {
  const token = localStorage.getItem(WEB_FCM_STORAGE_KEY);
  if (!token) {
    return;
  }

  try {
    if (accessToken) {
      await fetch(`${apiBaseUrl.replace(/\/$/, "")}/api/auth/fcm-token/web/unregister/`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${accessToken}`,
        },
        body: JSON.stringify({ token }),
      });
    }
    if (revokeLocalToken) {
      const messaging = await getFirebaseMessaging();
      if (messaging) {
        await deleteToken(messaging);
      }
    }
  } finally {
    localStorage.removeItem(WEB_FCM_STORAGE_KEY);
  }
}

/**
 * Subscribe to foreground FCM messages (when the portal tab is currently focused).
 * Returns an unsubscribe function.
 */
export async function subscribeForegroundNotifications(onNotification) {
  const messaging = await getFirebaseMessaging();
  if (!messaging) {
    return () => {};
  }

  return onMessage(messaging, (payload) => {
    const title = payload.notification?.title || payload.data?.title || "Insight Institute";
    const body = payload.notification?.body || payload.data?.body || "";
    const route = payload.data?.route || "";

    onNotification({
      title,
      body,
      route,
      data: payload.data || {},
      raw: payload,
    });
  });
}
```

### Step 3.6: React Hook `src/hooks/useWebPushNotifications.js`

Mount this hook once inside your authenticated layout (e.g., `AppLayout.jsx`), and call `unregisterWebPushNotifications({ accessToken })` inside your logout handler right before clearing the JWT.

```jsx
// src/hooks/useWebPushNotifications.js
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  registerWebPushNotifications,
  subscribeForegroundNotifications,
} from "../services/webPushService";

/**
 * Manages browser Web Push registration and foreground notification delivery.
 *
 * @param {object} params
 * @param {string|null} params.accessToken - Logged-in user's JWT token
 * @param {(notif: {title: string, body: string, route: string, data: object}) => void} [params.onToast] - In-app toast handler
 * @param {() => void} [params.onRefreshUnread] - Callback to refresh bell badge / unread notifications
 */
export function useWebPushNotifications({ accessToken, onToast, onRefreshUnread }) {
  const navigate = useNavigate();
  const [permission, setPermission] = useState(
    typeof window !== "undefined" && "Notification" in window ? Notification.permission : "unsupported"
  );
  const [isRegistered, setIsRegistered] = useState(false);

  // 1. On login / page reload: if permission is already 'granted', silently sync token with Django
  useEffect(() => {
    if (!accessToken) {
      setIsRegistered(false);
      return;
    }

    let cancelled = false;
    registerWebPushNotifications({ accessToken, promptIfDefault: false })
      .then((result) => {
        if (!cancelled && result.registered) {
          setIsRegistered(true);
        }
      })
      .catch((err) => console.warn("Web push sync failed:", err));

    return () => {
      cancelled = true;
    };
  }, [accessToken]);

  // 2. User-initiated enable button handler (recommended UX — avoids browser prompt blocking)
  const enableNotifications = useCallback(async () => {
    if (!accessToken) return false;
    const result = await registerWebPushNotifications({ accessToken, promptIfDefault: true });
    if ("Notification" in window) {
      setPermission(Notification.permission);
    }
    setIsRegistered(Boolean(result.registered));
    return Boolean(result.registered);
  }, [accessToken]);

  // 3. Foreground message listener (tab is active & focused)
  useEffect(() => {
    if (!accessToken) return;

    let unsubscribe = () => {};
    let active = true;

    subscribeForegroundNotifications((notif) => {
      if (!active) return;

      // Refresh unread count / notification dropdown immediately
      if (onRefreshUnread) {
        onRefreshUnread();
      }

      // Show in-app toast (Teams/WhatsApp style)
      if (onToast) {
        onToast(notif);
      } else if ("Notification" in window && Notification.permission === "granted") {
        // Optional fallback: native OS notification in foreground if no toast UI is wired
        const nativeNotif = new Notification(notif.title, {
          body: notif.body,
          icon: "/logo192.png",
        });
        nativeNotif.onclick = () => {
          window.focus();
          if (notif.route && notif.route.startsWith("/")) {
            navigate(notif.route);
          }
          nativeNotif.close();
        };
      }
    }).then((unsub) => {
      if (active) {
        unsubscribe = unsub;
      } else {
        unsub();
      }
    });

    return () => {
      active = false;
      unsubscribe();
    };
  }, [accessToken, navigate, onToast, onRefreshUnread]);

  return {
    permission,
    isRegistered,
    enableNotifications,
  };
}
```

### Step 3.7: Logout Wiring Example

Call `POST /api/auth/logout/` **before** clearing the JWT from `localStorage` so the backend removes that browser's FCM token and stops desktop notifications immediately:

```js
async function handleLogout() {
  const accessToken = localStorage.getItem("access_token");
  const webToken = localStorage.getItem("insight_web_fcm_token");

  if (accessToken) {
    try {
      await fetch(`${import.meta.env.VITE_API_BASE_URL.replace(/\/$/, "")}/api/auth/logout/`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${accessToken}`,
        },
        body: JSON.stringify(webToken ? { token: webToken } : {}),
      });
    } catch (err) {
      console.warn("Logout API call failed:", err);
    }
  }

  localStorage.removeItem("insight_web_fcm_token");
  localStorage.removeItem("access_token");
  localStorage.removeItem("refresh_token");
  window.location.href = "/login";
}
```

---

## 4. Verification Checklist

1. **Permission & Token**: Sign in on Chrome/Edge → click "Enable Desktop Notifications" → verify `POST /api/auth/fcm-token/web/` returns `200 OK` and `GET /api/auth/fcm-token/web/` shows the browser token.
2. **Foreground Push**: Keep the portal tab focused → call `POST /api/auth/test-notification/` → confirm in-app toast/foreground listener fires.
3. **Background Push**: Switch to another app or minimize the browser → call `POST /api/auth/test-notification/` → confirm OS desktop notification appears, and clicking it focuses/opens the portal tab at `data.route`.
4. **No Duplicate History**: Check `GET /api/auth/notifications/` — confirm only **1** `NotificationHistory` entry is created even when the user has both a mobile token and multiple desktop browser tokens.
5. **Mobile Untouched**: Confirm `GET /api/auth/fcm-token/` still returns the user's mobile token and Android/iOS notifications keep working identically.
6. **Logout Cleanup**: Log out → confirm `POST /api/auth/fcm-token/web/unregister/` removes only that browser's token, while mobile and other browsers keep receiving notifications.
