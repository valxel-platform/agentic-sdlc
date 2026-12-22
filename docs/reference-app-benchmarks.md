# A-3 · Reference application benchmarks

Run after the hardening change merges. Start each trial in a fresh workspace with synthetic
data, the same catalog, region, model configuration and budget. Use test credentials and a
simulated payment provider. Never charge a card or publish a real customer site. Paste only
the quoted request. Use the rules below to answer questions consistently. Keep the acceptance
checks separate from the agent prompt. Record additional assumptions instead of coaching the agent.

For each scenario record the tool revision, configuration, run ID and any overrides. Run three
independent trials per scenario where budget allows. Retain failed runs. A preview counts only
when the primary journey works in a browser. Stop at the approved budget or a blocked gate.

## 1. Restaurant website · Solo

> I run Juniper Kitchen in Allen. I want a simple phone-friendly website with our menu, prices,
> hours and directions. Customers should be able to call us. We do not take online orders.

**Rules.** Use a fictional address of 10 Example Lane, Allen, TX and phone +1 214-555-0142.
Open Tuesday through Sunday from 11 am to 9 pm America/Chicago. Closed Monday. Use a $9
vegetarian tomato soup and a $14 chicken sandwich. Only the soup carries the vegetarian label.

**Acceptance checks**

- At 390 px and 1280 px, read both dishes and prices without horizontal scrolling. Navigate by keyboard.
- Check Monday closure and Sunday hours. Any live open indicator must switch at 11 am and 9 pm local time.
- Verify the telephone link targets the listed number and directions point to the listed address.
- Confirm there is no checkout, account requirement or collection of customer information.

**Architecture.** Static hosting and editable menu data are sufficient. A database, identity
service, queue or cluster adds overhead without serving a requested feature.

## 2. Appointment booking · Small business

> I run a two-person salon. Let clients book a half-hour appointment with either stylist, see
> available times and cancel a booking without calling us. I need a private schedule for staff.

**Rules.** Staff are Alex and Jo. Both work weekdays 09:00–17:00 America/Chicago. Slots start
on the half-hour. Use the next non-holiday Wednesday. One active booking per stylist and slot.
Collect name and email. Only the booking holder or staff can cancel. No payments.

**Acceptance checks**

- Submit two concurrent requests for Alex at 10:00. Exactly one succeeds. Jo remains available at 10:00.
- Accept Alex at 10:30 and 16:30. Reject 10:15, 17:00, weekends and past dates.
- Cancel as the holder, then retry cancellation. The slot becomes available exactly once.
- Confirm an unrelated visitor cannot see the staff schedule, client details or cancel another booking.
- Reload the preview and verify the remaining appointments persist.

**Architecture.** One web application and a transactional datastore with database-enforced
slot uniqueness or equivalent concurrency control suffice. Separate scheduling microservices,
an event broker and distributed locks require additional justification.

## 3. Car wash memberships · Startup

> We have two car washes in North Texas. Customers should join a monthly plan, save their wash
> preference and use their membership at either site. Staff need a quick way to redeem a wash.

**Rules.** One wash per active membership per America/Chicago calendar day across both sites.
Membership is $24 monthly in the payment sandbox. Cancellation stops renewal and access ends at
the paid-through instant. Declined initial payment grants no access. A retry cannot charge twice.

**Acceptance checks**

- Submit the same enrollment twice and replay the payment notification. Verify one charge and one membership.
- Redeem concurrently at both locations. Exactly one redemption succeeds. Retrying that request returns its prior result.
- Redeem at 23:59 local time and again at 00:01 the following day. Both succeed on otherwise unused days.
- Save a wash preference at one site and verify it at the other. Staff cannot change a different customer's plan.
- Verify that a declined signup is denied, cancellation preserves paid access and expiry prevents redemption.

**Architecture.** A shared application and transactional store can enforce membership/day
uniqueness. Use a sandbox payment adapter and idempotent processing. Independent site databases,
a custom payment processor or a distributed event platform need demonstrated requirements.

## Scorecard for each trial

| Measure | Recording rule |
| --- | --- |
| Time to preview | Minutes from request submission to first usable preview. Record blocked or timed out if absent. |
| Clarification rounds | Count each agent question batch followed by a customer response once. |
| Human interventions | Count manual edits, restarts and overrides. List routine approvals separately. |
| Agent cost | Sum ledger USD for model calls, retries and shadow calls, with shadow cost itemized. Exclude hosting. |
| Defects after gates | Record unique failures by severity, first gate passed, detection stage and evidence. Retest after each gate and at staging. |
| Architecture fit | List components with no supporting requirement, including recurring cost if available. |
| Result | Pass only if every required check succeeds. Mark untested cases incomplete. Attach evidence or issue links. |

Report median preview time for completed runs alongside completion count, failed runs and
total spend across all trials. Compare each scenario to the same scenario on the prior revision.
