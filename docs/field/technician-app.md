# Technician app — quick guide (roadmap 2.4)

For maintenance technicians and supervisors on site. The app runs in the phone's browser and installs like an app;
there is nothing to download from a store.

## Install (once)

1. Open the address the facility manager gives you, ending in `/app/` (for example `https://ops.compound.example/app/`).
2. Sign in with your user name and password.
3. **Android (Chrome):** menu ⋮ › *Install app* (or *Add to Home screen*). **iPhone (Safari, iOS 16.4 or later):** Share ›
   *Add to Home Screen*, then open it from the home screen.
4. In *My alarms*, tap **Turn on alerts** and allow notifications. Alarms then reach the phone even when the app is
   closed. (The administrator must have set up the *App (Web Push)* channel, and the escalation policies must send *App*.)

## Use

| Tab | What you do |
|---|---|
| **My alarms** | The alarms of your rota. **Acknowledge**; **Put aside…** for 1, 4 or 8 hours with a reason (e.g. "technician on the way"); **Work order** opens a job from the alarm. *All* shows every alarm. |
| **Work orders** | Your jobs and the open ones. In a job: **Start**, add notes and photos, write **what was done**, then **Done**. Opening and closing are written in the alarm's journal. |
| **Scan** | Point the camera at the QR sticker on a pump, meter or panel: its card opens with live values, alarms and open jobs. Where the camera cannot read it, use the phone's own camera app on the sticker, or search by name. |
| **Readings** | Meter rounds: type each reading and **Save readings**. With no signal, the readings are kept on the phone and sent when the signal comes back (the bar shows how many wait). A reading lower than the last one, or out of range, is questioned: check the meter and confirm. |

The button **ع / EN** switches between Arabic and English. Arabic digits (١٢٣) are accepted in readings.

## دليل سريع

1. افتح العنوان الذي يعطيه لك مدير المرافق، وينتهي بـ `/app/`، وسجّل الدخول.
2. **أندرويد (كروم):** القائمة ⋮ › *تثبيت التطبيق*. **آيفون (سفاري):** مشاركة › *إضافة إلى الشاشة الرئيسية*.
3. في *إنذاراتي* اضغط **تفعيل التنبيهات** واسمح بالإشعارات، فتصلك الإنذارات والتطبيق مغلق.
4. **إنذاراتي:** إقرار، أو **تأجيل…** لساعة أو 4 أو 8 مع ذكر السبب، أو **أمر عمل**.
5. **أوامر العمل:** بدء العمل، ملاحظات وصور، ثم اكتب **ما تم عمله** واضغط **تم**.
6. **مسح:** وجّه الكاميرا إلى ملصق QR على المعدة لتظهر بياناتها الآن وإنذاراتها وأوامر العمل المفتوحة.
7. **القراءات:** اكتب كل قراءة ثم **حفظ القراءات**. بدون إشارة تُحفظ على الهاتف وتُرسل عند عودتها.

## For the administrator

- Link each technician's user to his name: Alarms › Who is told › People › *User name*.
- Print QR stickers: Assets › select an area or a piece of equipment › **QR stickers** (A4, three across; print at 100 %).
- Set up alerts: Alarms › Who is told › Delivery › *Technician app (Web Push)*: a contact address for the push services
  (`mailto:…`). Then tick *App* in the escalation steps.
- Meter rounds are defined through `POST /api/rounds` (a screen for them is planned); see `platform/README.md`.
