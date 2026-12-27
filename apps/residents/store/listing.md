# Opcare Residents – store listing (English and Arabic)

Character limits are the stores' own (App Store: name 30, subtitle 30, keywords 100, promotional text 170, description
4,000; Google Play: name 30, short description 80, full description 4,000). Each text below fits.

| Field | Value |
|---|---|
| App name | **Opcare Residents** · Arabic: **أوبكير للسكان** |
| Bundle / package id | `com.opcareservices.residents` |
| Category | App Store: *Lifestyle* (secondary *Utilities*) · Google Play: *House & Home* |
| Price | Free (the owners' association pays Opcare per villa) |
| Age rating | 4+ (App Store) · Everyone (Google Play): no user-generated content shared publicly, no ads, no purchases in the app |
| Support URL | https://www.opcareservices.com/residents (or `mailto:info@opcareservices.com`) |
| Marketing URL | https://www.opcareservices.com |
| Privacy policy URL | https://www.opcareservices.com/residents/privacy (upload `platform/web/resident/privacy.html`; each compound also serves it at `/resident/privacy.html`) |
| Contact e-mail | info@opcareservices.com |
| Copyright | © 2026 Opcare Smart Services |

## English

**Subtitle (App Store, 30):** Your villa, your compound

**Short description (Google Play, 80):** Your villa's meters, bills, requests, passes and notices from your compound.

**Promotional text (App Store, 170):** Pay your service charge and utility bills by card, wallet or at Fawry, follow your requests, and give visitors a pass the gate checks – all for your own villa.

**Keywords (App Store, 100):** compound,villa,residents,service charge,utility bill,meter,visitor pass,maintenance,Fawry,Egypt

**Description:**

Opcare Residents brings your villa and your compound to your phone. Your owners' association invites you; you sign in with your mobile number and see your own villa – nobody else's.

YOUR METERS
• Electricity, water and gas use: today, this month and last month, with the last 30 days.
• An alert when your water meter shows water running all night – catch a leak before the bill does.

FEES AND BILLS
• Your service charge and your monthly utility bills, with each meter's reading.
• Pay by card or mobile wallet on Paymob's secure page, or with a reference number at any Fawry outlet, bank app or wallet.
• A receipt for every payment, in Arabic or English, and a reminder before the due date.

REQUESTS
• Ask the management for a repair, add a photo, and follow it until it is done.

VISITOR PASSES
• Make a pass for a visitor in seconds; the guard scans its code at the gate, and it works once.

NOTICES
• Your association's news, from water cuts to pool maintenance, as a notification.

Arabic first, English with one tap. Opcare Residents works with compounds that run the Opcare platform: if your compound has not set it up yet, ask your owners' association.

## العربية

**العنوان الفرعي (App Store، 30):** فيلتك ومجمعك في هاتفك

**الوصف القصير (Google Play، 80):** عدادات فيلتك وفواتيرك وطلباتك وتصاريح زوارك وإعلانات مجمعك.

**النص الترويجي (App Store، 170):** ادفع رسوم الخدمة وفواتير المرافق بالبطاقة أو المحفظة أو في فوري، وتابع طلباتك، وأصدر تصاريح لزوارك تتحقق منها البوابة – لفيلتك أنت فقط.

**الكلمات المفتاحية (App Store، 100):** مجمع,فيلا,سكان,رسوم الخدمة,فاتورة,عداد,كهرباء,مياه,تصريح زائر,صيانة,فوري

**الوصف:**

يجلب أوبكير للسكان فيلتك ومجمعك إلى هاتفك. تدعوك جمعية الملاك، فتسجّل الدخول برقم هاتفك المحمول وترى فيلتك أنت – لا فيلا غيرك.

عداداتك
• استهلاك الكهرباء والمياه والغاز: اليوم وهذا الشهر والشهر الماضي، مع آخر 30 يومًا.
• تنبيه حين يُظهر عداد المياه جريانًا طوال الليل – اكتشف التسرب قبل أن تكشفه الفاتورة.

الرسوم والفواتير
• رسوم الخدمة وفواتير المرافق الشهرية، مع قراءة كل عداد.
• ادفع بالبطاقة أو المحفظة الإلكترونية في صفحة Paymob الآمنة، أو برقم مرجعي في أي منفذ فوري أو تطبيق بنك أو محفظة.
• إيصال لكل دفعة، بالعربية أو الإنجليزية، وتذكير قبل موعد الاستحقاق.

الطلبات
• اطلب إصلاحًا من الإدارة، وأضف صورة، وتابعه حتى ينتهي.

تصاريح الزوار
• أصدر تصريحًا لزائرك في ثوانٍ؛ يمسح الحارس رمزه عند البوابة، ويعمل مرة واحدة.

الإعلانات
• أخبار جمعيتك، من انقطاع المياه إلى صيانة حمام السباحة، كإشعار.

بالعربية أولًا، والإنجليزية بلمسة واحدة. يعمل أوبكير للسكان مع المجمعات التي تشغّل منصة أوبكير: إن لم يكن مجمعك قد أعدّها بعد، فاسأل جمعية الملاك.

## Screenshots

`python apps/residents/store/screenshots.py` makes them from the digital twin (Opcare Gardens) in both languages:
`appstore-6.9/` (1320×2868), `appstore-6.5/` (1284×2778) and `play-phone/` (1080×1920); five screens each: the villa's
meters, the monthly bill with its Fawry reference, a visitor pass, a service request, a notice. Upload the Arabic set
for the Arabic listing and the English set for the English one. Google Play also needs a feature graphic (1024×500).
