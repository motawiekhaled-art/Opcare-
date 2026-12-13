# Usability test — operator screens (roadmap step 2.3)

**Pass criterion (roadmap card 2.3):** three operators finish the ten tasks **unaided**.
**Who:** three staff of the compound who will use the screens: for example a gate guard, a maintenance technician and a
control-room operator. Nobody from Opcare. They must not have seen the screens before.
**Where:** the pilot platform (digital twin) on a control-room PC, plus a phone for task 10.
**Time:** about 40 minutes per person: 5 min welcome, 25 min tasks, 10 min questionnaire.
**Language:** the tasks are read in Arabic (column on the right); the screens are in Arabic from task 1.

The same ten tasks run automatically on every change to the platform
(`pilots/gated-community/tests/test_gc6_usability_tasks.py`). The automatic run proves each task can be done; this
test proves people can do it.

---

## 1. Before the session (moderator)

1. Start the pilot in test mode on the session PC:

   ```
   python pilots/gated-community/run.py --usability --no-cameras
   ```

   - It creates the accounts `operator1`, `operator2` and `operator3`; the password is printed on the screen.
   - It generates two days of history, so task 7 has data.
   - It opens a **moderator console** in the same window; you start the incidents from there.

2. Open `http://localhost:8090/` in the browser, signed out. On the phone, on the same Wi-Fi, open `http://<the PC's
   address>:8090/` (in test mode the pilot accepts connections from the network; allow port 8090 in the PC's firewall).
3. Have a stopwatch, this sheet, and one score sheet per participant (section 5).
4. Moderator console commands:

   | Command | What happens |
   |---|---|
   | `pump_trip pump=2` | booster pump P-2 trips |
   | `villa_leak villa=c-012` | villa C-012: water running continuously |
   | `clear` | everything back to normal |
   | `who` | who is on call now (to check task 8) |

---

## 2. Welcome (read aloud)

| English | العربية |
|---|---|
| Thank you for helping us. We are testing the screens, not you. If something is hard, it is the screen's fault, and that is exactly what we need to find. | شكرًا لمساعدتك. نحن نختبر الشاشات وليس أنت. إذا كان شيء ما صعبًا فالعيب في الشاشة، وهذا بالضبط ما نريد أن نعرفه. |
| I will read ten small tasks. Please say out loud what you are looking at and what you think, while you work. | سأقرأ عليك عشر مهام صغيرة. من فضلك قل بصوت عالٍ ما تنظر إليه وما تفكر فيه أثناء العمل. |
| I cannot help you during a task. If you are stuck, tell me "I give up" and we move on. That is fine. | لا أستطيع مساعدتك أثناء المهمة. إذا توقفت قل "لا أعرف" وننتقل للمهمة التالية، ولا مشكلة في ذلك. |
| Nothing you do can break anything: this is a copy of the compound, not the real one. | لا يمكن أن تُفسد أي شيء: هذه نسخة تجريبية من الكمبوند وليست الحقيقية. |

---

## 3. The ten tasks

Read each task exactly as written. Start the stopwatch when you finish reading. Stop it when the participant gives the
answer or completes the action. **Unaided** means no hint of any kind. If you had to help, write **A** (assisted). If
the participant gave up or took longer than the limit, write **F** (failed).

| # | Before reading (moderator) | Task (English) | المهمة (العربية) | Success when | Limit |
|---|---|---|---|---|---|
| 1 | Browser signed out, in English | Sign in with the user name and password on this card, and make the screens Arabic. | سجّل الدخول باسم المستخدم وكلمة المرور الموجودين على هذه البطاقة، واجعل الشاشات باللغة العربية. | The overview screen is shown in Arabic | 2 min |
| 2 | — | What is the water level in ground tank T-1 now? | ما منسوب المياه في الخزان الأرضي T-1 الآن؟ | The level is read correctly, within 2 % | 2 min |
| 3 | — | Which booster pumps are running now? | ما مضخات الضخ التي تعمل الآن؟ | The right pumps are named (running pumps are drawn dark) | 2 min |
| 4 | Type `pump_trip pump=2`, wait 5 s, then read | An alarm has just come in. Find which equipment it is about, and acknowledge it. | وصل إنذار للتو. اعرف الجهاز الذي يخصه، ثم قم بالإقرار به. | P-2 is named and the alarm is acknowledged | 3 min |
| 5 | Type `clear` | How much electricity is neighbourhood C using now? | كم تستهلك منطقة الحي C من الكهرباء الآن؟ | The value is read, in kW | 2 min |
| 6 | — | Is gate 2 open or closed, and how many visitors are inside through it? | هل البوابة 2 مفتوحة أم مغلقة، وكم عدد الزوار بالداخل منها؟ | State and number are both right | 2 min |
| 7 | — | Look at the level of tank T-1 over the last 24 hours. Was it lower this morning than it is now? | انظر إلى منسوب الخزان T-1 خلال آخر 24 ساعة. هل كان أقل صباح اليوم مما هو الآن؟ | The 24-hour trend is opened, and the answer matches it | 3 min |
| 8 | — | Which maintenance technician is on call now? | من هو فني الصيانة المناوب الآن؟ | The right name (check with `who`) | 2 min |
| 9 | Type `villa_leak villa=c-012`, wait 20 s | Villa C-012 has a water-leak alarm. The technician is on his way. Find the villa, and put its alarm aside for one hour with the reason "technician on the way". | الفيلا C-012 بها إنذار تسريب مياه، والفني في الطريق. ابحث عن الفيلا، وأجّل إنذارها لمدة ساعة مع ذكر السبب "الفني في الطريق". | The alarm is shelved for 1 h with a reason | 3 min |
| 10 | Type `clear`. Give the phone, signed in as the same user | On this phone: what is the pressure of the main water header now? | على هذا الهاتف: ما ضغط خط المياه الرئيسي الآن؟ | The header pressure is read, in bar | 3 min |

**After each task**, ask: *"How easy was that, from 1 (very hard) to 7 (very easy)?"*
"ما مدى سهولة ذلك، من 1 (صعب جدًا) إلى 7 (سهل جدًا)؟" Write the number in the score sheet (column SEQ).

---

## 4. After the tasks: questionnaire (SUS, 10 questions)

Read each statement; the participant answers 1 (strongly disagree) to 5 (strongly agree).

| # | English | العربية |
|---|---|---|
| 1 | I think I would like to use these screens often. | أعتقد أنني سأرغب في استخدام هذه الشاشات كثيرًا. |
| 2 | I found the screens unnecessarily complicated. | وجدت الشاشات معقدة بلا داعٍ. |
| 3 | I thought the screens were easy to use. | وجدت الشاشات سهلة الاستخدام. |
| 4 | I would need someone technical to help me use them. | سأحتاج إلى شخص فني ليساعدني في استخدامها. |
| 5 | The parts of the screens fit well together. | أجزاء الشاشات متناسقة مع بعضها. |
| 6 | There was too much inconsistency in the screens. | كان هناك عدم اتساق كبير في الشاشات. |
| 7 | Most people would learn to use these screens very quickly. | أغلب الناس سيتعلمون استخدام هذه الشاشات بسرعة. |
| 8 | The screens were very awkward to use. | كانت الشاشات مُربكة جدًا في الاستخدام. |
| 9 | I felt confident using the screens. | شعرت بالثقة أثناء استخدام الشاشات. |
| 10 | I needed to learn a lot before I could get going. | احتجت إلى تعلم الكثير قبل أن أبدأ. |

**SUS score:** for odd items subtract 1 from the answer; for even items subtract the answer from 5; add the ten
results and multiply by 2.5. That gives 0 to 100. Above 68 is above average; 80 or more is good.

Finally, ask: *"What was the hardest thing? What would you change?"*
"ما أصعب شيء واجهته؟ وماذا تريد أن تغيّر؟" Write down the answer word for word.

---

## 5. Score sheet (one per participant)

Participant: ____________  Job: ____________  Date: ____________  Moderator: ____________

| # | Task | Result (U / A / F) | Time (mm:ss) | Wrong turns | SEQ (1–7) | Notes |
|---|---|---|---|---|---|---|
| 1 | Sign in, Arabic | | | | | |
| 2 | Level of T-1 | | | | | |
| 3 | Pumps running | | | | | |
| 4 | Alarm: find, acknowledge | | | | | |
| 5 | Neighbourhood C electricity | | | | | |
| 6 | Gate 2 and visitors | | | | | |
| 7 | T-1 over 24 h | | | | | |
| 8 | Technician on call | | | | | |
| 9 | Villa leak: find, shelve | | | | | |
| 10 | Phone: header pressure | | | | | |

U = unaided, A = assisted, F = failed or gave up. **Wrong turns:** each time the participant opened a screen or menu
that was not on the way to the answer.

SUS answers (1–5): 1 __ 2 __ 3 __ 4 __ 5 __ 6 __ 7 __ 8 __ 9 __ 10 __  SUS score: ____

---

## 6. The result

| | Operator 1 | Operator 2 | Operator 3 |
|---|---|---|---|
| Tasks unaided (of 10) | | | |
| Total time | | | |
| SUS score | | | |

- **Passed:** all three operators did all ten tasks unaided.
- **Not passed:** list every task that was assisted or failed, with what the participant said. Each one is a change to a
  screen; fix it, then run that task again with a new participant.

Send the three score sheets to Opcare.

> A simulated run of this kit (three staff roles, two rounds) and the fixes it led to: [hmi-2.3-simulated-session.md](hmi-2.3-simulated-session.md). It does not replace the session with real staff.
