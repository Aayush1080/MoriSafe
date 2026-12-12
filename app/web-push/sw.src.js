/* MoriSafe push receiver: shows alerts while the app is closed. Source of public/firebase-messaging-sw.js.
   Settings come from /push-config.js. */
import { initializeApp } from 'firebase/app';
import { getMessaging } from 'firebase/messaging/sw';

// Registered first, so it runs before the Firebase one: tapping an alert opens (or returns to) the app.
self.addEventListener('notificationclick', (event) => {
  event.stopImmediatePropagation();
  event.notification.close();
  const d = event.notification.data || {};
  const data = (d.FCM_MSG && d.FCM_MSG.data) || d;
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const win = wins.find((c) => 'focus' in c);
    if (win) { await win.focus(); win.postMessage({ type: 'morisafe-push-tap', data }); }
    else await self.clients.openWindow('/');
  })());
});

const cfg = self.MORISAFE_PUSH;
if (cfg && cfg.firebase && cfg.firebase.apiKey) {
  // Creating the messaging instance is enough: notification messages are shown by Firebase itself.
  getMessaging(initializeApp(cfg.firebase));
}
