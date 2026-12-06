# Order Supervisor (Sagepilot take-home)

A small supervisor that watches courier events for late parcels. It gives every late order exactly one owner, drafts an honest WhatsApp update that waits for the support lead's approval, follows up when things go quiet, and closes the case on delivery.

## Run it

Python 3.11, no dependencies.

```bash
python replay.py
```

This replays the case from the brief on a simulated clock (09:20 delay, 09:21 duplicate, 10:20 silence, 11:00 delivery). It prints every step and writes the full trace, including the prompt for each decision, to `output/trace.json`.

To see a changed input change the result (the courier sends a revised date):

```bash
python replay.py --eta 2026-12-09
```

## Files

| File | What it does |
|---|---|
| `data/sample.json` | Order feed (SP-1042 / TR-77, approver = support lead) |
| `supervisor.py` | State, duplicate check, ownership, approval queue, reminders, trace |
| `decision.py` | The agent: the prompt a real LLM would get, plus an offline stub that follows it |
| `replay.py` | Simulated clock that feeds the events and prints what the support lead would see |

## How it works

**Where data enters**
- `handle_webhook(event, now)`: the courier webhook (in production, `POST /webhooks/courier`).
- `tick(now)`: the clock moving forward (in production, a scheduler every few minutes). This is how silence is noticed without any new webhook.

**Where actions leave**
- `handoff()`: the case is assigned to one human owner.
- `queue_message()`: a customer message goes into the local approval queue. Nothing is ever sent directly.
- `approve_message()`: the support lead approves, and this is where the WhatsApp API would be called (stubbed).

**Flow for one event:** log the input → ignore it if the `event_id` was already seen → find the order by `tracking_id` → open the case (first time only, with one handoff) → build the facts → the agent decides → apply the decision → log everything.

**Decision contract.** The agent receives only these facts: `order_id, status, eta, owner, has_draft, minutes_silent`. It returns `{action, message, reason}`. The prompt is in `decision.py` and is saved with every decision in the trace. `decide()` is an offline stub with the same contract, so swapping in a real LLM only means replacing that one function with a call that sends `build_prompt(facts)` and parses the JSON reply.

**Swapping in a real LLM.** Only `decide()` changes; `supervisor.py` stays the same. The LLM reply is validated before anything happens:
- `action` must be one of the known actions (`draft`, `draft_and_request_eta`, `remind_owner`, `close`, `none`).
- A draft action must include a message.
- If `eta` is missing, the message must not contain a date, so the model can't invent one.
- If validation fails, the case goes to the owner as "agent reply invalid, please handle". Nothing is guessed.

Every customer message still goes through the approval queue, so even a bad model reply can't reach a customer.

| Situation | Action |
|---|---|
| Delayed, no ETA | Draft "we're checking" message + task to get the ETA from the courier + reminder in 60 min |
| Delayed, with ETA | Draft message with that date + reminder |
| 60+ min silent | Remind the owner with the case history, schedule the next reminder |
| Delivered | Cancel unsent draft, queue delivery message, close tasks, cancel reminder, close case |

## What the replay shows

- **09:20:** case opened, **1 handoff** to the support lead, draft MSG-1 queued for approval, ETA task created, reminder set for 10:20. No delivery date is invented.
- **09:21:** the same E-51 arrives again and is ignored. Still one draft and one handoff. What we know: the courier says "delayed" with no revised ETA. The support lead owns the next update.
- **10:20:** no new webhook. The clock check reminds the support lead and lists everything that has already happened, so nobody has to ask.
- **11:00:** E-52 delivered. The unsent delay draft is cancelled, the delivery message is queued for approval, the ETA task is closed, the 11:20 reminder is cancelled and the case is closed.

## Trade-offs and gaps

- **State is in memory.** Production would use a database, with the `event_id` uniqueness check enforced there.
- **One order and one owner.** Routing across several agents, shift handover and SLA rules are out of scope for the pilot.
- **The agent is a rules stub, not a live LLM,** so the run is free, offline and repeatable. The prompt is the contract a real model would follow.
- **The delivery message is queued even if the delay message was never approved.** I kept it because the brief says to replace the unsent draft, but the support lead can reject it. A follow-up rule could send it only if the customer had already heard about the delay.
- **Times are simple `HH:MM` strings on one day.** Production would use full timestamps with time zones.
- **Not built:** a real WhatsApp/courier integration, a UI for the approval queue, auto-chasing the courier API.

---

## Merchant recap (for the support lead)

Hi,

**What we're piloting first:** late parcels where the courier says "delayed" but gives no new date. That's when customers chase you most and when two teammates are most likely to both reply, or both wait. Sagepilot notices the delay as soon as the courier tells us, gives the order one owner (you), and has a message ready for you to approve before the customer has to ask.

**What I'd like to check with you:**
- Who should chase the courier for the new date during the pilot? I've assumed it's you, the same person who approves messages, so there's only one owner per order.
- How quickly do you want a reminder if nothing changes? I've used 60 minutes.

**The message I'd submit for your approval:**

> Hi, your order SP-1042 is running late. We're checking with the courier and will update you within 2 hours.

It doesn't promise a delivery date, because the courier hasn't given us one.

**Who owns the next update:** you. Sagepilot will remind you after 60 minutes of silence, with everything that has happened so far. When the parcel is delivered, it cancels any unsent delay message, drafts a short "delivered" note for you, and closes the order.

**What we'll defer:** automatically asking the courier for the new date. For the pilot, a person does it, so we can see how often the courier actually replies.

**How we'll measure success:** the share of delayed orders where the customer messages us first. To set the baseline, we'll count this from last month's WhatsApp conversations and delayed shipments before switching the pilot on. Success means that number drops, with no orders getting two replies.

**When we'd pause the pilot:**
- any customer gets a wrong, duplicate or unapproved message
- messages wait more than about 30 minutes for approval during working hours, so customers end up chasing anyway

**Not finished yet:** no live WhatsApp or courier connection (both are simulated), and no screen for the approval queue. Those are the next steps if the pilot looks right to you.
