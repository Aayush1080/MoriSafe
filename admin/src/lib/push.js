// Alerts on the reviewer's phone when a citizen sends a new report that needs review (Android app only).
// Needs VITE_PUSH_ENABLED=true AND android/app/google-services.json in the build: registering for push without
// Firebase configured crashes the app on Android, so build-admin-apk.ps1 sets the flag only when the file exists.
import { Capacitor } from '@capacitor/core';
import { api } from './api';

const KEY = 'morisafe_admin_push_token';
export const CHANNEL = 'review';
export const pushAvailable = () => Capacitor.isNativePlatform() && import.meta.env.VITE_PUSH_ENABLED === 'true';

const remember = (t) => { try { localStorage.setItem(KEY, t); } catch { /* optional */ } };
const recall = () => { try { return localStorage.getItem(KEY); } catch { return null; } };
const forget = () => { try { localStorage.removeItem(KEY); } catch { /* optional */ } };

/* Asks for permission, registers this phone with the server and wires the taps. Safe to call on every start. */
export async function startPush({ onOpen, onReceive } = {}) {
  if (!pushAvailable()) return false;
  try {
    const { PushNotifications } = await import('@capacitor/push-notifications');
    // Android 8+ shows a pop-up only on a channel created with the highest importance; the server names this id.
    try { await PushNotifications.createChannel({ id: CHANNEL, name: 'New reports to review', description: 'A citizen sent a report that needs review', importance: 5, visibility: 1, vibration: true }); } catch { /* already exists */ }
    let p = await PushNotifications.checkPermissions();
    if (p.receive === 'prompt' || p.receive === 'prompt-with-rationale') p = await PushNotifications.requestPermissions();
    if (p.receive !== 'granted') return false;
    await PushNotifications.removeAllListeners(); // avoid doubled handlers when called again after a re-sign-in
    await PushNotifications.addListener('registration', async (t) => {
      remember(t.value);
      try { await api('/api/admin/devices', { method: 'PUT', body: { push_token: t.value, platform: 'android' } }); }
      catch (e) { console.warn('could not register this phone for alerts', e); }
    });
    await PushNotifications.addListener('registrationError', (e) => console.warn('push registration failed', e));
    await PushNotifications.addListener('pushNotificationReceived', () => { if (onReceive) onReceive(); }); // app open: refresh the list
    await PushNotifications.addListener('pushNotificationActionPerformed', (a) => { if (onOpen) onOpen((a && a.notification && a.notification.data) || {}); }); // tapped: open the review queue (or the report itself)
    await PushNotifications.register();
    return true;
  } catch (e) {
    console.warn('push unavailable', e);
    return false;
  }
}

/* Sign-out: tell the server to stop sending to this phone. Never blocks signing out. */
export async function stopPush() {
  const t = recall();
  if (!t) return;
  try { await api('/api/admin/devices', { method: 'DELETE', body: { push_token: t } }); } catch { /* the server also drops unseen phones */ }
  forget();
}
