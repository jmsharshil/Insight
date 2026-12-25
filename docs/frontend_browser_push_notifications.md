# Frontend: Desktop Browser Push Notifications (React + Firebase FCM)

This guide adds **desktop/laptop browser push notifications** to the
existing React frontend while keeping the current mobile FCM
implementation unchanged.

It assumes the Django backend already has these authenticated endpoints:

-   `POST /api/auth/fcm-token/web/` --- register or refresh the
    signed-in user's browser FCM token.
-   `POST /api/auth/fcm-token/web/unregister/` --- unregister a browser
    token (or all browser tokens if your backend supports
    `{ "all": true }`).

Adjust the URL prefix if your Django project mounts these routes under a
different API prefix.

------------------------------------------------------------------------

## 1. What the frontend will do

1.  Initialize Firebase using the **existing Firebase project**.
2.  Ask for notification permission only after the user clicks an
    enable-notifications control.
3.  Register a service worker.
4.  Get a browser-specific FCM token using the Firebase **Web Push
    certificate (VAPID) public key**.
5.  Send that token to the Django registration endpoint with the user's
    access token.
6.  Handle messages while the app is open with `onMessage`.
7.  Let the service worker display notifications while the app is in the
    background or closed.
8.  Unregister the browser token when the user explicitly disables
    browser notifications or signs out, according to your product's
    desired behavior.

**Do not remove or replace the existing mobile FCM token flow.** Mobile
and browser tokens are separate.

------------------------------------------------------------------------

## 2. Install Firebase

From the React project directory:

``` bash
npm install firebase
```

Use the Firebase project already used by your mobile app. In Firebase
Console:

1.  Open **Project settings → General → Your apps**.
2.  Add a **Web app** if one does not already exist.
3.  Copy its web app configuration.
4.  Open **Project settings → Cloud Messaging → Web configuration**.
5.  Generate or copy the Web Push certificate key pair and use the **Key
    pair (public VAPID key)** in the frontend.

The VAPID public key is not a server secret. Never put a service-account
JSON file or private key in the React app.

------------------------------------------------------------------------

## 3. Add environment variables

For **Vite**, add these to `.env`:

``` env
VITE_FIREBASE_API_KEY=your_api_key
VITE_FIREBASE_AUTH_DOMAIN=your-project.firebaseapp.com
VITE_FIREBASE_PROJECT_ID=your-project-id
VITE_FIREBASE_STORAGE_BUCKET=your-project.appspot.com
VITE_FIREBASE_MESSAGING_SENDER_ID=your_sender_id
VITE_FIREBASE_APP_ID=your_web_app_id
VITE_FIREBASE_VAPID_KEY=your_public_vapid_key

VITE_API_BASE_URL=https://your-api-domain.com
```

For **Create React App**, use the same names with `REACT_APP_` instead
of `VITE_`, and update the environment reads in the code below.

Restart the development server after changing `.env`. Do not commit real
environment files containing private credentials. Firebase web config
and the VAPID public key are intended to be public; your API
authentication token is not.

------------------------------------------------------------------------

## 4. Create the Firebase client

Create `src/firebase.js`:

``` javascript
import { initializeApp } from "firebase/app";
import { getMessaging, isSupported } from "firebase/messaging";

const firebaseConfig = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID,
  storageBucket: import.meta.env.VITE_FIREBASE_STORAGE_BUCKET,
  messagingSenderId: import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID,
  appId: import.meta.env.VITE_FIREBASE_APP_ID,
};

export const firebaseApp = initializeApp(firebaseConfig);

export async function getFirebaseMessaging() {
  // Messaging is not supported in every browser/environment.
  const supported = await isSupported();
  return supported ? getMessaging(firebaseApp) : null;
}

export const firebaseVapidKey = import.meta.env.VITE_FIREBASE_VAPID_KEY;
```

If your project uses Create React App, replace
`import.meta.env.VITE_...` with `process.env.REACT_APP_...`.

------------------------------------------------------------------------

## 5. Create the service worker

Create this file at:

`public/firebase-messaging-sw.js`

The file must be served from the site root, so the deployed URL should
be:

`https://your-frontend-domain.com/firebase-messaging-sw.js`

Use the Firebase **compat** SDK in this service worker:

``` javascript
/* global importScripts, firebase, self */

importScripts(
  "https://www.gstatic.com/firebasejs/10.13.2/firebase-app-compat.js"
);
importScripts(
  "https://www.gstatic.com/firebasejs/10.13.2/firebase-messaging-compat.js"
);

firebase.initializeApp({
  apiKey: "YOUR_FIREBASE_API_KEY",
  authDomain: "YOUR_FIREBASE_AUTH_DOMAIN",
  projectId: "YOUR_FIREBASE_PROJECT_ID",
  storageBucket: "YOUR_FIREBASE_STORAGE_BUCKET",
  messagingSenderId: "YOUR_FIREBASE_MESSAGING_SENDER_ID",
  appId: "YOUR_FIREBASE_APP_ID",
});

const messaging = firebase.messaging();

messaging.onBackgroundMessage((payload) => {
  const notificationTitle =
    payload.notification?.title || payload.data?.title || "New notification";

  const notificationOptions = {
    body: payload.notification?.body || payload.data?.body || "",
    icon: "/favicon.ico",
    data: {
      url: payload.data?.url || "/",
    },
  };

  self.registration.showNotification(notificationTitle, notificationOptions);
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();

  const targetUrl = new URL(
    event.notification.data?.url || "/",
    self.location.origin
  ).href;

  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(
      (clientList) => {
        for (const client of clientList) {
          if (client.url === targetUrl && "focus" in client) {
            return client.focus();
          }
        }

        if (self.clients.openWindow) {
          return self.clients.openWindow(targetUrl);
        }
      }
    )
  );
});
```

Replace the Firebase config placeholders with the same **web app
config** used in `src/firebase.js`.

Keep the Firebase SDK versions consistent between the service worker and
your installed Firebase package where practical. If your app already has
a service worker (for example, a PWA service worker), do not overwrite
it blindly. Integrate the Firebase messaging code into the existing
worker or configure the workers deliberately.

> Important: If the FCM payload already includes a `notification`
> object, Firebase/browser behavior may display it automatically in the
> background. Avoid displaying the same notification twice. Test using
> the exact payload sent by your Django backend. The handler above is
> intended for data payloads and payloads where your worker is
> responsible for displaying the notification.

------------------------------------------------------------------------

## 6. Create browser notification API helpers

Create `src/services/webPushService.js`:

``` javascript
import { getToken, deleteToken, onMessage } from "firebase/messaging";
import {
  getFirebaseMessaging,
  firebaseVapidKey,
} from "../firebase";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL;

// Replace this function with the way your app stores its access token.
// Do not use a Firebase service-account credential in the browser.
function getAccessToken() {
  return localStorage.getItem("access_token");
}

function authHeaders() {
  const accessToken = getAccessToken();

  if (!accessToken) {
    throw new Error("You must be signed in to enable browser notifications.");
  }

  return {
    "Content-Type": "application/json",
    Authorization: `Bearer ${accessToken}`,
  };
}

async function postToBackend(path, body) {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    method: "POST",
    headers: authHeaders(),
    body: JSON.stringify(body),
  });

  if (!response.ok) {
    const responseText = await response.text();
    throw new Error(
      `Notification API failed (${response.status}): ${responseText}`
    );
  }

  return response.status === 204 ? null : response.json().catch(() => null);
}

export async function enableBrowserNotifications() {
  if (!("Notification" in window)) {
    throw new Error("This browser does not support notifications.");
  }

  if (!("serviceWorker" in navigator)) {
    throw new Error("This browser does not support service workers.");
  }

  if (!firebaseVapidKey) {
    throw new Error("Firebase VAPID public key is not configured.");
  }

  const messaging = await getFirebaseMessaging();

  if (!messaging) {
    throw new Error("Firebase messaging is not supported in this browser.");
  }

  const permission = await Notification.requestPermission();

  if (permission !== "granted") {
    throw new Error(
      permission === "denied"
        ? "Notifications are blocked in browser settings."
        : "Notification permission was not granted."
    );
  }

  const registration = await navigator.serviceWorker.register(
    "/firebase-messaging-sw.js"
  );

  await navigator.serviceWorker.ready;

  const browserToken = await getToken(messaging, {
    vapidKey: firebaseVapidKey,
    serviceWorkerRegistration: registration,
  });

  if (!browserToken) {
    throw new Error("Firebase did not return a browser notification token.");
  }

  await postToBackend("/api/auth/fcm-token/web/", {
    token: browserToken,
    browser: navigator.userAgent,
    device_name: navigator.platform || "Desktop browser",
  });

  return { token: browserToken, permission };
}

export async function disableBrowserNotifications({ removeFirebaseToken = true } = {}) {
  const messaging = await getFirebaseMessaging();

  // Ask the backend to deactivate this browser's token.
  // The backend should identify the signed-in user from the access token.
  let currentToken = null;

  if (messaging) {
    try {
      currentToken = await getToken(messaging, {
        vapidKey: firebaseVapidKey,
      });
    } catch {
      // The token may no longer be available; backend all=true can be used
      // only if the user explicitly intends to remove every browser token.
    }
  }

  if (currentToken) {
    await postToBackend("/api/auth/fcm-token/web/unregister/", {
      token: currentToken,
    });
  }

  if (removeFirebaseToken && messaging) {
    await deleteToken(messaging);
  }
}

export async function listenForForegroundMessages(callback) {
  const messaging = await getFirebaseMessaging();

  if (!messaging) {
    return () => {};
  }

  return onMessage(messaging, (payload) => {
    callback(payload);
  });
}
```

### Adapt the API authentication

The `getAccessToken()` function above is a placeholder. Replace it with
your project's existing authentication/token helper.

For example: - If you use Axios with an interceptor, call your existing
Axios instance instead of `fetch`. - If your access token is stored
under another key, use that key. - If your API uses a different
authorization scheme, match the existing frontend API calls.

The API paths above assume `VITE_API_BASE_URL` is the domain only, such
as `https://api.example.com`. If it already includes `/api`, remove
`/api` from the paths to avoid duplicating the prefix.

**Backend contract to verify:** the registration view should accept
`token` (or `fcm_token`) and the unregister view should accept `token`.
If your implementation uses different field names or response behavior,
update the helper to match it exactly.

------------------------------------------------------------------------

## 7. Add an Enable Notifications control

Add this to an appropriate settings page or notification preferences
area. Do not request permission automatically on page load.

Example `src/components/BrowserNotificationSettings.jsx`:

``` jsx
import { useState } from "react";
import {
  enableBrowserNotifications,
  disableBrowserNotifications,
} from "../services/webPushService";

export default function BrowserNotificationSettings() {
  const [status, setStatus] = useState(
    "Notification permission: " +
      (typeof Notification === "undefined"
        ? "unsupported"
        : Notification.permission)
  );
  const [loading, setLoading] = useState(false);

  async function handleEnable() {
    setLoading(true);

    try {
      await enableBrowserNotifications();
      setStatus("Browser notifications are enabled on this device.");
    } catch (error) {
      setStatus(error.message || "Could not enable notifications.");
    } finally {
      setLoading(false);
    }
  }

  async function handleDisable() {
    setLoading(true);

    try {
      await disableBrowserNotifications();
      setStatus("Browser notifications were disabled on this device.");
    } catch (error) {
      setStatus(error.message || "Could not disable notifications.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <section>
      <h3>Desktop browser notifications</h3>
      <p>{status}</p>

      <button type="button" onClick={handleEnable} disabled={loading}>
        {loading ? "Please wait..." : "Enable notifications"}
      </button>

      <button type="button" onClick={handleDisable} disabled={loading}>
        {loading ? "Please wait..." : "Disable on this browser"}
      </button>
    </section>
  );
}
```

Use your existing design system and styling rather than keeping the
plain buttons if your portal already has reusable components.

------------------------------------------------------------------------

## 8. Handle notifications while the React app is open

Register a foreground listener after the user is authenticated. For
example, in an authenticated app layout or a notification provider:

``` jsx
import { useEffect } from "react";
import { listenForForegroundMessages } from "./services/webPushService";

export default function ForegroundNotificationListener() {
  useEffect(() => {
    let unsubscribe;

    listenForForegroundMessages((payload) => {
      const title =
        payload.notification?.title ||
        payload.data?.title ||
        "New notification";

      const body =
        payload.notification?.body ||
        payload.data?.body ||
        "";

      // Replace with your portal's toast system.
      console.log("Foreground notification:", { title, body, payload });

      // Example:
      // toast.info(`${title}: ${body}`);
      //
      // Optionally refresh the relevant notification list or unread count.
    })
      .then((stopListening) => {
        unsubscribe = stopListening;
      })
      .catch((error) => {
        console.error("Unable to listen for FCM messages:", error);
      });

    return () => {
      if (unsubscribe) unsubscribe();
    };
  }, []);

  return null;
}
```

Render this component once inside the authenticated part of your
application. Replace `console.log` with the portal's existing
toast/notification UI. Do not show a second system notification for a
foreground message unless that is intentional.

------------------------------------------------------------------------

## 9. Sign-out behavior

Choose the behavior that matches your product:

-   **Keep browser registration on sign-out:** Usually best if the same
    browser should receive notifications for the next time this user
    signs in. On the next sign-in, call `enableBrowserNotifications()`
    only if the user has already opted in; refresh the backend
    association for the current user.
-   **Unregister on sign-out:** Call `disableBrowserNotifications()`
    before clearing the access token. This prevents that browser token
    from remaining associated with the signed-in account.

If multiple people can sign in on the same browser, unregister the old
user's browser token before switching accounts. Do not call an
`all: true` unregister operation unless the user intends to remove all
browser registrations for that account.

------------------------------------------------------------------------

## 10. HTTPS and browser requirements

-   Production must use **HTTPS**. `localhost` is generally permitted
    for development.
-   The service worker file must be reachable at
    `/firebase-messaging-sw.js`.
-   The user must grant notification permission.
-   The browser must support the required Firebase Messaging APIs.
-   Browser notification settings or operating-system focus modes may
    suppress visible notifications.
-   Test in the actual browsers your institute users use (for example,
    Chrome and Edge on desktop).

------------------------------------------------------------------------

## 11. Testing checklist

-   [ ] Firebase web app config is correct.
-   [ ] VAPID public key is configured.
-   [ ] `firebase-messaging-sw.js` is served from the frontend root.
-   [ ] Frontend runs on HTTPS (or localhost during development).
-   [ ] Permission is requested only after a user action.
-   [ ] A browser token is returned by `getToken()`.
-   [ ] `POST /api/auth/fcm-token/web/` receives the token with the
    signed-in user's authorization.
-   [ ] A `WebFCMToken` record is created/updated for the correct user.
-   [ ] A foreground message is received while the portal is open.
-   [ ] A background notification appears while the portal is in another
    tab or closed.
-   [ ] Clicking the notification opens the intended portal route.
-   [ ] Unregistering deactivates the correct browser token.
-   [ ] Existing Android/iOS notifications still work.
-   [ ] Test with two different browsers or browser profiles to confirm
    multiple browser tokens work.

------------------------------------------------------------------------

## 12. Common problems

  -----------------------------------------------------------------------
  Problem                             What to check
  ----------------------------------- -----------------------------------
  `getToken()` returns an error       VAPID key, Firebase project config,
                                      notification permission, service
                                      worker path, HTTPS

  Service worker not found            Confirm `/firebase-messaging-sw.js`
                                      loads directly in the browser

  Backend returns 401                 Confirm the existing access token
                                      is attached as
                                      `Authorization: Bearer ...`

  Backend returns 404                 Check `VITE_API_BASE_URL` and
                                      whether it already includes `/api`

  Token is created but no             Confirm backend sends to the
  notification appears                browser token and includes a valid
                                      Web Push payload

  Notification appears twice          Check whether both the browser
                                      automatically displays a
                                      `notification` payload and your
                                      service worker also calls
                                      `showNotification()`

  Works in foreground only            Inspect service worker registration
                                      and the backend's FCM Web Push
                                      payload

  Works on localhost but not          Check HTTPS, service worker
  production                          scope/path, deployed environment
                                      variables, and browser permission
  -----------------------------------------------------------------------

------------------------------------------------------------------------

## 13. Important integration notes for this project

1.  Keep the existing mobile `fcm_token` logic intact.
2.  Browser tokens should be stored and removed through the new
    `/fcm-token/web/` endpoints.
3.  Use the same authenticated API client and access-token handling
    already used by the institute portal.
4.  Add the enable/disable control to the existing notification settings
    UI.
5.  Use the existing toast system for foreground messages.
6.  Ensure the backend's Web Push payload includes a title/body and, if
    required, a route URL. The service worker above reads
    `payload.data.url`.
7.  Do not expose Firebase service-account credentials in frontend code.
8.  Do not automatically request notification permission on every login
    or page load. Ask the user to opt in.

**Before deployment:** verify the exact backend request fields, URL
prefix, and FCM payload shape against the Django implementation. This
guide provides the frontend integration pattern; those project-specific
details must match your actual backend code.
