# Opcare Residents – Android and iOS

The residents' app (`platform/web/resident`) in a Capacitor shell, for Google Play and the App Store. It is the same
code as the web app: `scripts/build-www.mjs` copies it into `www/` and adds `src/native.js`, which

- asks once for the **compound's address** (the one on the owners' association's welcome letter) and checks it answers;
- gives the app **push notifications** through Firebase Cloud Messaging (Android, and iOS through Firebase's APNs link);
- opens the **payment page** (Paymob) in the in-app browser and refreshes the charges when it closes;
- hands **receipts** to the phone's share sheet;
- refreshes when the app comes back to the front.

One app serves every compound: each resident's phone talks only to its own compound's server. The server answers the
app's origins (`capacitor://localhost`, `https://localhost`) on the residents' routes only; sign-in is a bearer token the
app keeps, never a cookie.

## Build

Needs Node 24, Python 3 with Pillow; Android Studio (JDK 21) for Android, Xcode for iOS.

```bash
cd apps/residents
npm ci
npm run android        # www/, android/ (Capacitor), launcher icons
cd android && ./gradlew assembleDebug          # or open the folder in Android Studio
npm run ios            # www/, ios/, the App Store icon; then open ios/App in Xcode
```

`android/` and `ios/` are made by `npx cap add` and are not kept in the repository; CI (`.github/workflows/apps.yml`)
builds both on every change to the app and keeps the debug APK for 14 days. `npm run licences` checks every package.

## Push (once, by Opcare)

1. Create a Firebase project (for example `opcare-residents`) and add an Android app `com.opcareservices.residents`
   and an iOS app with the same bundle id. Put `google-services.json` in `android/app/` and
   `GoogleService-Info.plist` in `ios/App/App/` before a release build. These two files identify the app, not a
   secret, but they are made per Firebase project, so they are not in the repository.
2. iOS: in Xcode, add the *Push Notifications* capability, and upload the APNs key (.p8) to the Firebase project
   (Project settings → Cloud Messaging).
3. Make a service account key for the project (Project settings → Service accounts). On each compound's server, store
   the JSON as a secret (for example `fcm-service-account`) and set **Alarms → Notify → Channels → Push**: *Firebase
   project id* and *Firebase service account (secret name)*. Residents who press *Turn on alerts on this phone* in the
   app then get leak alerts, notices and payment confirmations.

## Store releases (on Opcare's own machine)

Signing keys never go into this repository or its CI.

- **Android**: make an upload key (`keytool -genkeypair -v -keystore opcare-upload.jks -alias opcare -keyalg RSA -keysize 4096 -validity 10000`)
  and keep it offline with a backup; enrol in Play App Signing. In Android Studio: *Build → Generate Signed App Bundle*.
  Raise `versionCode`/`versionName` in `android/app/build.gradle` for each release.
- **iOS**: an Apple Developer account for Opcare Smart Services; in Xcode set the team, then *Product → Archive* and
  upload to App Store Connect.
- Store listing: name *Opcare Residents*; Arabic and English descriptions; the privacy policy must say the app
  shows the villa's meters, requests, passes and charges from the resident's own compound server, and that push
  tokens are kept on that server only.
