# Opcare Residents – privacy answers for the stores

What the app handles is described in the privacy policy (`platform/web/resident/privacy.html`). Below are the answers for
each store's form. "Collected" in the stores' sense means sent off the phone: here, to the resident's own compound
server (operated by the owners' association with Opcare as provider), or to the notification services.

## Google Play – Data safety

- Does your app collect or share any of the required user data types? **Yes**
- Is all of the user data collected by your app encrypted in transit? **Yes** (HTTPS only)
- Do you provide a way for users to request that their data is deleted? **Yes**: the account deletion URL below.

| Data type | Collected | Shared | Optional | Purposes |
|---|---|---|---|---|
| Personal info › Name | Yes | No | No | App functionality, Account management |
| Personal info › Email address | Yes | No | Yes (phone sign-in works without it) | App functionality, Account management |
| Personal info › Phone number | Yes | No | No | App functionality, Account management |
| Personal info › Other info (visitor's name and car plate on a pass) | Yes | No | Yes | App functionality |
| Photos and videos › Photos (on a service request) | Yes | No | Yes | App functionality |
| App activity › Other user-generated content (service requests) | Yes | No | Yes | App functionality |
| Financial info › Purchase history (the villa's charges and payments) | Yes | No | No | App functionality |
| Device or other IDs (the notification token) | Yes | No | Yes | App functionality (notifications) |

Not collected: location, contacts, calendar, messages, audio, health, files, web browsing, app info and performance,
advertising IDs. Card or wallet numbers are entered on Paymob's own page, not in the app.

**Account deletion URL:** https://www.opcareservices.com/residents/privacy#delete (residents ask their owners'
association, or write to info@opcareservices.com; the association deletes the account under **Admin → Residents**).

## Apple – App Privacy

- Do you or your third-party partners collect data from this app? **Yes**
- Tracking: **No** (no data used to track across apps or websites; no ads).

| Data type | Linked to the user | Used for tracking | Purpose |
|---|---|---|---|
| Contact Info › Name | Yes | No | App Functionality |
| Contact Info › Email Address | Yes | No | App Functionality |
| Contact Info › Phone Number | Yes | No | App Functionality |
| User Content › Photos or Videos | Yes | No | App Functionality |
| User Content › Customer Support (service requests) | Yes | No | App Functionality |
| User Content › Other User Content (visitor passes) | Yes | No | App Functionality |
| Purchases › Purchase History (the villa's charges) | Yes | No | App Functionality |
| Identifiers › Device ID (the notification token) | Yes | No | App Functionality |

**Export compliance:** the app uses only the encryption built into iOS (HTTPS). Set `ITSAppUsesNonExemptEncryption` to
`NO` in `ios/App/App/Info.plist`, or answer "No" to "uses non-exempt encryption" in App Store Connect.

**Sign in with Apple:** not required: the app has no third-party or social sign-in (phone code, or e-mail and password
issued by the association).

**Payments:** the charges are the association's fees for real-world services (service charge, utilities), paid on
Paymob's page or at Fawry, so Apple's in-app purchase rules do not apply (App Review Guideline 3.1.5(a) – goods and
services used outside the app). Google Play's payments policy likewise exempts payment for physical goods and services.
