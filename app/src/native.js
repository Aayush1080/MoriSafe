/* Device features. In the Android/iOS app these use Capacitor plugins; in a browser they fall back
   to the web APIs the prototype used, so the same build also runs as a website for testing. */
import { Capacitor } from '@capacitor/core';

export const isNative = Capacitor.isNativePlatform();
export const platform = Capacitor.getPlatform(); // 'android' | 'ios' | 'web'

/* Native camera (never the gallery: photos must be taken on the spot). Returns a Blob, or null if the person cancelled.
   Already resized by the camera plugin, so the app does not process it a second time. */
export async function nativePhoto() {
  const { Camera, CameraResultType, CameraSource } = await import('@capacitor/camera');
  try {
    const p = await Camera.getPhoto({
      source: CameraSource.Camera,
      resultType: CameraResultType.Uri,
      quality: 80,
      width: 1280,
      correctOrientation: true,
      saveToGallery: false,
    });
    return await (await fetch(p.webPath)).blob();
  } catch (e) {
    if (/cancel/i.test(String(e && e.message))) return null;
    throw e;
  }
}
/* Loads the camera code in the background so the first photo opens without waiting for it. */
export function preloadCamera() { if (isNative) import('@capacitor/camera').catch(() => {}); }

const toPos = (p) => ({ lat: p.coords.latitude, lng: p.coords.longitude, accuracy: p.coords.accuracy });

export async function getPosition() {
  if (isNative) {
    const { Geolocation } = await import('@capacitor/geolocation');
    return toPos(await Geolocation.getCurrentPosition({ enableHighAccuracy: true, timeout: 10000 }));
  }
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) return reject(new Error('Location is not available on this device.'));
    navigator.geolocation.getCurrentPosition((p) => resolve(toPos(p)), reject, { enableHighAccuracy: true, timeout: 10000 });
  });
}

/* True when location access was already granted, so watching it shows no permission prompt. */
export async function locationGranted() {
  try {
    if (isNative) {
      const { Geolocation } = await import('@capacitor/geolocation');
      return (await Geolocation.checkPermissions()).location === 'granted';
    }
    if (navigator.permissions && navigator.permissions.query) return (await navigator.permissions.query({ name: 'geolocation' })).state === 'granted';
  } catch (e) {}
  return false;
}

export async function watchPosition(onPos, onErr) {
  if (isNative) {
    const { Geolocation } = await import('@capacitor/geolocation');
    return Geolocation.watchPosition({ enableHighAccuracy: true, timeout: 15000 }, (p, err) => (err ? onErr(err) : p && onPos(toPos(p))));
  }
  if (!navigator.geolocation) return onErr(new Error('unavailable'));
  return navigator.geolocation.watchPosition((p) => onPos(toPos(p)), onErr, { enableHighAccuracy: true, maximumAge: 10000, timeout: 15000 });
}

/* Android 8+ shows a pop-up (heads-up) alert only on a channel with the highest importance. Created once;
   push messages from the server name the same channel id ("alerts"). */
export const ALERT_CHANNEL = 'alerts';
let channelDone = false;
async function ensureChannel() {
  if (!isNative || channelDone) return;
  channelDone = true;
  const ch = { id: ALERT_CHANNEL, name: 'Incident alerts', description: 'New reports published near you', importance: 5, visibility: 1, vibration: true };
  try { const { LocalNotifications } = await import('@capacitor/local-notifications'); await LocalNotifications.createChannel(ch); } catch (e) {}
}

/* In-app notifications: shown while the app is running (no Firebase needed). */
export async function notificationPermission(ask) {
  if (isNative) {
    const { LocalNotifications } = await import('@capacitor/local-notifications');
    let p = await LocalNotifications.checkPermissions();
    if (ask && p.display !== 'granted') p = await LocalNotifications.requestPermissions();
    return p.display === 'granted';
  }
  if (!('Notification' in window)) return false;
  if (ask && Notification.permission === 'default') await Notification.requestPermission();
  return Notification.permission === 'granted';
}

let nextId = Math.floor(Date.now() / 1000) % 100000;
export async function notify(title, body) {
  try {
    if (!(await notificationPermission(false))) return false;
    if (isNative) {
      const { LocalNotifications } = await import('@capacitor/local-notifications');
      await ensureChannel();
      await LocalNotifications.schedule({ notifications: [{ id: nextId++, title, body, channelId: ALERT_CHANNEL }] });
    } else {
      const reg = 'serviceWorker' in navigator ? await navigator.serviceWorker.getRegistration() : null;
      if (reg && reg.showNotification) await reg.showNotification(title, { body, icon: '/icon-192.png' }); // iPhone only allows this form
      else new Notification(title, { body });
    }
    return true;
  } catch (e) {
    return false;
  }
}

/* Background push via Firebase. Only enabled when VITE_PUSH_ENABLED=true AND google-services.json is in
   the Android project: calling register() without Firebase configured crashes the app on Android. */
export async function setupPush(onToken, onMessage) {
  if (!isNative) return setupWebPush(onToken, onMessage);
  if (import.meta.env.VITE_PUSH_ENABLED !== 'true') return false;
  try {
    const { PushNotifications } = await import('@capacitor/push-notifications');
    await ensureChannel();
    try { await PushNotifications.createChannel({ id: ALERT_CHANNEL, name: 'Incident alerts', description: 'New reports published near you', importance: 5, visibility: 1, vibration: true }); } catch (e) {}
    let p = await PushNotifications.checkPermissions();
    if (p.receive === 'prompt' || p.receive === 'prompt-with-rationale') p = await PushNotifications.requestPermissions();
    if (p.receive !== 'granted') return false;
    await PushNotifications.addListener('registration', (t) => onToken(t.value));
    await PushNotifications.addListener('registrationError', (e) => console.warn('push registration failed', e));
    await PushNotifications.addListener('pushNotificationReceived', (n) => onMessage && onMessage(n, false));
    await PushNotifications.addListener('pushNotificationActionPerformed', (a) => onMessage && onMessage(a.notification, true));
    await PushNotifications.register();
    return true;
  } catch (e) {
    console.warn('push unavailable', e);
    return false;
  }
}

/* Web push (iPhone home-screen app and desktop browsers): the same Firebase project and the same server messages as the
   Android app, so the server needs no changes. Everything here stays off until /push-config.js is filled in. */
const webCfg = () => {
  const c = typeof window !== 'undefined' && window.MORISAFE_PUSH;
  return c && c.vapidKey && c.firebase && c.firebase.apiKey && c.firebase.messagingSenderId ? c : null;
};
const isIOS = typeof navigator !== 'undefined' && (/iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1));
const isStandalone = () => (window.matchMedia && matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true;
/* 'off' (not set up / the Android app) | 'install' (iPhone: add to Home Screen first) | 'unsupported' | 'ask' | 'denied' | 'on' */
export function webPushState() {
  if (isNative || !webCfg()) return 'off';
  if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) return isIOS && !isStandalone() ? 'install' : 'unsupported';
  if (Notification.permission === 'denied') return 'denied';
  return Notification.permission === 'granted' ? 'on' : 'ask';
}
let webOnToken = null, webOnMsg = null, webStart = null;
/* ask=true must run from a tap (iPhone only shows the permission question after a tap). Returns true once a push address exists. */
export async function enableWebPush(ask) {
  if (webPushState() === 'off') return false;
  try {
    if (ask && Notification.permission === 'default') await Notification.requestPermission();
    if (Notification.permission !== 'granted') return false;
    const url = '/webpush.js'; // a ready-made file next to the app (not part of this bundle), so the Android build is unaffected
    webStart = webStart || import(/* @vite-ignore */ url).then((m) => m.start(webCfg(), (n) => webOnMsg && webOnMsg(n, false)));
    const r = await webStart;
    if (r && r.token && webOnToken) { webOnToken(r.token); return true; }
  } catch (e) {
    webStart = null;
    console.warn('web push unavailable', e);
  }
  return false;
}
async function setupWebPush(onToken, onMessage) {
  webOnToken = onToken; webOnMsg = onMessage;
  if (webPushState() === 'off') return false;
  // Tapping an alert while the app is closed or in the background: the service worker tells the page.
  if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('message', (e) => {
    if (e.data && e.data.type === 'morisafe-push-tap' && onMessage) onMessage({ data: e.data.data || {} }, true);
  });
  return webPushState() === 'on' ? enableWebPush(false) : false; // already allowed earlier: nothing to ask
}

/* Android back button: handler returns true if it handled the press; otherwise the app closes. */
export async function onBackButton(handler) {
  if (!isNative) return;
  const { App } = await import('@capacitor/app');
  App.addListener('backButton', () => { if (!handler()) App.exitApp(); });
}

export async function onResume(handler) {
  if (isNative) {
    const { App } = await import('@capacitor/app');
    App.addListener('resume', handler);
  } else {
    document.addEventListener('visibilitychange', () => document.visibilityState === 'visible' && handler());
  }
}
