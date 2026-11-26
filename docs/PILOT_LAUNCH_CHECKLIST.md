# Pilot launch checklist

Tick each line on the **staging site**, with test accounts, before inviting a real participant.
"Expect" says what you should see. If you see something else, stop and fix it first.

## 0. Sign-offs (outside the software)
- [ ] Lawyer reviewed: consent text, privacy notice, your reporting duties, data location (EU).
- [ ] Safeguarding professional reviewed: the caregiver review steps and INCIDENT_RESPONSE.md.
- [ ] Independent security re-check read (docs/pilot-security-recheck.md): no High finding open in the code; its five deployed-site checks done.
- [ ] You accept in writing the open Medium findings listed in PILOT_ASSUMPTIONS.md.

## 1. Staging deployment
- [ ] Steps 1–7 of STAGING_DEPLOYMENT.md done. `pilot_preflight` ends with "Configuration checks passed".
- [ ] The site opens only on `https://`; typing `http://` redirects.
- [ ] Admin dashboard "הכתובת שלך לפי השרת" shows a different address on Wi-Fi and on mobile data (sign-in protection depends on this).
- [ ] A forged address is ignored: run `curl -s -o /dev/null -H "Fly-Client-IP: 1.2.3.4" https://my-pilot.fly.dev/account/login/` a few times, then check with the reviewer's item 2 in pilot-security-recheck.md (ask me to run this check with you after deployment).
- [ ] Each administrator has signed in once on the phone or computer they would use in an incident.
- [ ] No "דמו" label anywhere; `admin@demo.invalid` cannot sign in.
- [ ] Two administrators can sign in. Both have read INCIDENT_RESPONSE.md.

## 2. E-mail sign-up and consent
- [ ] Sign up as a parent with a real mailbox. Expect: a 6-digit code by e-mail within a minute.
- [ ] Wrong code is refused; the right code works.
- [ ] Consent screen shows version `pilot-v2`; nothing works before agreeing.
- [ ] Withdraw consent, then agree again. Expect: you drop out and come back.

## 3. Community approval
- [ ] Admin creates a community and one invitation per role.
- [ ] A parent code is refused on a caregiver account, and the other way round.
- [ ] A person who asks to join without a code stays "ממתין לאישור מנהל" until an admin approves.

## 4. Caregiver review and accurate status wording
- [ ] New caregiver submits their profile. Expect status "הוגש", and they do **not** appear to parents.
- [ ] Admin tries to approve with no review step ticked. Expect: refused.
- [ ] Admin ticks only the steps actually done and approves. Expect: the caregiver appears to parents in the same community only.
- [ ] Parent opens the caregiver profile. Expect: ticked steps with a date, the others marked "לא בוצע", the "מה לא נבדק" list, experience marked "דיווח עצמי".
- [ ] Nowhere does the site say background check, criminal record cleared, verified safe, or similar.
- [ ] Approved caregiver changes their first name. Expect: approval removed, back in the admin queue, gone from matches.

## 5. Location permission and manual fallback
- [ ] On a phone, tap "שימוש במיקום שלי (משוער)" and **deny**. Expect: a clear message and the neighbourhood list.
- [ ] Tap again and **allow**. Expect: "המיקום המשוער נקלט" and the nearest neighbourhood selected.
- [ ] Results show approximate distance ("בקירוב"); no travel time anywhere.
- [ ] The caregiver's view of the request shows the neighbourhood name only.

## 6. Real Zoom introduction
- [ ] `zoom_check --create-test-meeting --keep` printed a join link, and two devices joined that meeting.
- [ ] In the app: caregiver answers "אני זמין/ה", parent taps "בקשת שיחת היכרות". Expect: "הצטרפות לשיחה" for both.
- [ ] Both see the notice (external service, not recorded) before the link opens.
- [ ] Two different people on two devices actually see and hear each other. Nothing is recorded.
- [ ] Break it on purpose (wrong secret): expect "לא הצלחנו ליצור את השיחה" with a retry, and an admin can paste a link instead.
- [ ] Until every line above is ticked, keep `VIDEO_PROVIDER = "manual"` and paste links by hand.

## 7. Concern reporting and admin response
- [ ] Participant files a report from a request. Expect: confirmation; both admins get an e-mail; the other party gets nothing.
- [ ] Admin opens the report, opens the message thread. Expect: the viewing appears in the audit log.
- [ ] Admin records what was done and closes the report.
- [ ] A named person checks the queue every day.

## 8. Suspension and emergency stop
- [ ] Admin suspends a test account. Expect: that person sees "החשבון מושעה"; their open requests are cancelled; the other side is e-mailed.
- [ ] Admin turns on the emergency stop. Expect: red banner for everyone; no searching, new requests, answers, messages, decisions or video.
- [ ] Turn it off from the server: `fly ssh console -C "pilot-manage kill_switch off"`. Expect: banner gone.
- [ ] Both administrators have done this once themselves.

## 9. The safety gate (must stay true)
- [ ] `pilot_preflight` shows "[OK] Real child handover is disabled in code".
- [ ] After a parent chooses "מתאים לי – ממשיכים" the screen says the process ends here and no child should be handed over.
- [ ] No address, child name, payment or pickup field exists anywhere.

## Then
Invite the first 2–3 real participants you know personally, watch the first requests yourself,
and review after one week before inviting more.
