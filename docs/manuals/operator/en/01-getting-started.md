# Getting started

The Opcare Data Acquisition Platform collects the readings of your equipment as they happen: pumps, meters, chillers,
gates, lifts and fire panels, among others. It keeps their history, raises alarms, and helps you act on them.

This manual is for the people who watch the site and look after it day to day: operators, shift supervisors and
technicians. Each page of the platform has a **?** button at the top. It opens the chapter that explains that page.

## Signing in

1. Open the address your administrator gave you, for example `https://daq.your-site.com:8443`.
2. Type your user name and password, then press **Sign in**.
3. The first time, you are asked to choose your own password: at least 10 characters, with letters and a digit, and not your user name.
4. After 5 wrong passwords the account waits 5 minutes before you can try again.

If your organization uses single sign-on, open **Sign in with your organization**, type your organization's code and
choose your company's sign-in. You then use your usual work password.

> Note: after 60 minutes without activity you are signed out. Sign in again; nothing you saved is lost.

## The page

- **The menu** down the side (on the left in English, on the right in Arabic) leads to the parts of the platform you may use, grouped by job: Operate, Maintain, Energy and production, Analyse, Reporting, Configure, Business and Administration. You see only what your role allows.
  - The page you are on is marked, and its sub-pages (for example Energy's utility bills and tariffs) show under it.
  - Type in **Search the menu** to find a page; Enter opens it.
  - Close a group you rarely use, or collapse the menu to icons with the arrow beside the search box. The menu remembers both on this computer.
  - On a phone, the **menu button** at the top opens it.
- **The live indicator** (Live, Connecting, Offline) shows whether values are arriving right now.
- **The ع button** switches the whole interface to Arabic. **EN** switches it back.
- **Your name** opens the password change.
- **Sign out** ends your session. Always sign out on a shared computer.
- **Training** has the courses and the certification exams: pass one and you get a certificate anyone can check.

## Roles

| Role | Can |
|---|---|
| Viewer | see live values, history, alarms, screens and reports |
| Operator | as viewer, and acknowledge and shelve alarms, write the shift logbook, open and work on work orders |
| Engineer | as operator, and approve maintenance requests and change configuration |
| Administrator | everything, including people and licences |

Your role can also be given on part of the site only. For example, the security contractor may operate the gates and
nothing else. Then you see only that part.

## The phone app

Technicians use the platform's phone app. On your phone, open the address followed by `/app/` (for example
`https://daq.your-site.com:8443/app/`), sign in, and choose **Add to Home Screen**. It is described in
[Work orders and the field app](operator/05-work-orders-and-field-app).
