/* Web push settings for iPhone and browsers. Leave empty to keep web push off (the Android app does not use this file).
   Fill in from the Firebase console, in the SAME Firebase project the Android app and the server use:
     firebase = Project settings > General > Your apps > Web app > SDK setup and configuration
     vapidKey = Project settings > Cloud Messaging > Web Push certificates > Key pair (the public key)
   These values are public identifiers (every web page that uses Firebase shows them), not secrets. */
self.MORISAFE_PUSH = {
  firebase: { apiKey: '', authDomain: '', projectId: '', storageBucket: '', messagingSenderId: '', appId: '' },
  vapidKey: ''
};
