/* MoriSafe web push, page side. Loaded on demand by the app (never in the Android/iOS apps).
   Uses the same Firebase project as the Android app, so the server needs no changes: it already sends to any
   Firebase push address it has stored. Source of public/webpush.js; rebuild with web-push/build.sh. */
import { initializeApp } from 'firebase/app';
import { getMessaging, getToken, onMessage, isSupported } from 'firebase/messaging';

export async function start(cfg, onMsg) {
  if (!(await isSupported())) throw new Error('Push is not supported in this browser.');
  const app = initializeApp(cfg.firebase);
  const messaging = getMessaging(app);
  const reg = await navigator.serviceWorker.register('/firebase-messaging-sw.js');
  await navigator.serviceWorker.ready;
  const token = await getToken(messaging, { vapidKey: cfg.vapidKey, serviceWorkerRegistration: reg });
  if (!token) throw new Error('No push address was issued.');
  // A message that arrives while the app is open (the system shows nothing then).
  onMessage(messaging, (m) => onMsg({ title: m.notification && m.notification.title, body: m.notification && m.notification.body, data: m.data || {} }));
  return { token };
}
