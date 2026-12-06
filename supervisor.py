"""Order Supervisor: watches courier events and makes sure every late order
has exactly one owner, a reviewed customer message, and a follow-up.

ENTRY POINTS (data comes in):
    handle_webhook(event, now)   - a courier webhook arrives
    tick(now)                    - the clock moves forward (checks for silence)

EXIT POINTS (actions go out):
    queue_message(...)           - customer message goes to the approval queue
    handoff(...)                 - case is assigned to a human owner
    approve_message(...)         - the owner approves; this is where WhatsApp would be called
"""
import json
import os

from decision import decide, build_prompt

REMINDER_AFTER_MINUTES = 60

# ---------------------------------------------------------------------------
# Data: load the order feed and connect it to the courier feed
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(BASE_DIR, "data", "sample.json")) as f:
    data = json.load(f)

# The courier only knows the tracking ID, so this lookup connects the two records.
orders_by_tracking = {}
for order in data["orders"]:
    orders_by_tracking[order["tracking_id"]] = order

# ---------------------------------------------------------------------------
# State (in memory; production would use a database)
# ---------------------------------------------------------------------------
seen_event_ids = set()   # already processed courier events (duplicate check)
cases = {}               # order_id -> case (status, owner, reminder, ...)
approval_queue = []      # customer messages waiting for the support lead
tasks = []               # internal to-dos for the team (e.g. get ETA from courier)
trace = []               # audit log: every input, decision and action


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def to_minutes(hhmm):
    """'09:20' -> 560 (minutes since midnight), so we can subtract times."""
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def add_minutes(hhmm, extra):
    """'09:20' + 60 -> '10:20'."""
    total = to_minutes(hhmm) + extra
    return f"{total // 60:02d}:{total % 60:02d}"


def log(now, kind, detail, order_id=None):
    """Record one line in the trace and print it."""
    entry = {"time": now, "kind": kind, "order_id": order_id, "detail": detail}
    trace.append(entry)
    print(f"{now}  [{kind}]  {detail}")


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------
def get_or_create_case(order, now):
    """Return the case for this order, creating it (and handing it off) if new."""
    order_id = order["order_id"]
    if order_id not in cases:
        cases[order_id] = {
            "order_id": order_id,
            "tracking_id": order["tracking_id"],
            "status": "open",
            "owner": None,
            "handoffs": 0,
            "last_update": now,        # time of the last courier event
            "courier_status": None,    # what the courier last told us
            "revised_eta": None,
            "pending_draft_id": None,  # message waiting for approval
            "reminder_at": None,       # when we nudge the owner if nothing happens
        }
        log(now, "ACTION", f"Opened case for {order_id}", order_id)
        handoff(cases[order_id], order["approver"], now)
    return cases[order_id]


def history_summary(order_id):
    """Short history of one order, used in reminders so the team knows what happened."""
    lines = []
    for e in trace:
        if (e["order_id"] == order_id and e["kind"] in ("HANDOFF", "ACTION")
                and not e["detail"].startswith("Reminder for")):
            lines.append(f"{e['time']} {e['detail']}")
    return lines


# ---------------------------------------------------------------------------
# ENTRY POINT 1: courier webhook
# ---------------------------------------------------------------------------
def handle_webhook(event, now):
    """A courier event arrives here (in production: POST /webhooks/courier)."""
    log(now, "INPUT", f"Courier event {event['event_id']}: {event['tracking_id']} "
                      f"{event['status']}, revised_eta={event.get('revised_eta')}")

    # 1. Duplicate check: the courier sometimes sends the same event twice.
    if event["event_id"] in seen_event_ids:
        log(now, "SKIP", f"Duplicate {event['event_id']} ignored, nothing re-sent")
        return
    seen_event_ids.add(event["event_id"])

    # 2. Connect the courier record to our order using the tracking ID.
    order = orders_by_tracking.get(event["tracking_id"])
    if order is None:
        log(now, "SKIP", f"Unknown tracking ID {event['tracking_id']}, needs a human")
        return

    # 3. Find (or open) the case and record the update.
    case = get_or_create_case(order, now)
    if case["status"] == "closed":
        log(now, "SKIP", "Case already closed", case["order_id"])
        return
    case["last_update"] = now
    case["courier_status"] = event["status"]
    case["revised_eta"] = event.get("revised_eta")

    # 4. Ask the agent what to do, then do it.
    facts = build_facts(case, event["status"], event.get("revised_eta"), now)
    run_agent(case, facts, now)


# ---------------------------------------------------------------------------
# ENTRY POINT 2: the clock moves forward (no webhook needed)
# ---------------------------------------------------------------------------
def tick(now):
    """Check open cases for silence. In production a scheduler calls this every few minutes."""
    log(now, "CLOCK", f"Checking open cases at {now}")
    for case in cases.values():
        due = case["reminder_at"]
        if case["status"] == "open" and due is not None and to_minutes(now) >= to_minutes(due):
            facts = build_facts(case, "silent", None, now)
            run_agent(case, facts, now)


# ---------------------------------------------------------------------------
# The agent loop: facts -> decision -> actions
# ---------------------------------------------------------------------------
def build_facts(case, status, eta, now):
    """Everything the agent is allowed to know, in one dict (the decision contract)."""
    return {
        "order_id": case["order_id"],
        "status": status,
        "eta": eta,
        "owner": case["owner"],
        "has_draft": case["pending_draft_id"] is not None,
        "minutes_silent": to_minutes(now) - to_minutes(case["last_update"]),
    }


def run_agent(case, facts, now):
    prompt = build_prompt(facts)   # what a real LLM would receive
    decision = decide(facts)       # offline stub with the same contract
    log(now, "DECISION", f"{decision['action']} (reason: {decision['reason']})",
        case["order_id"])
    trace[-1]["prompt"] = prompt   # keep the prompt in the trace for inspection
    apply_decision(case, decision, now)


def apply_decision(case, decision, now):
    action = decision["action"]
    order_id = case["order_id"]

    if action == "draft_and_request_eta":
        queue_message(case, decision["message"], now)
        create_task(case, f"Get revised ETA from courier for {case['tracking_id']}", now)
        schedule_reminder(case, now)

    elif action == "draft":
        queue_message(case, decision["message"], now)
        schedule_reminder(case, now)

    elif action == "remind_owner":
        history = history_summary(order_id)
        log(now, "ACTION", f"Reminder to {case['owner']}: {order_id} still open, "
                           f"no courier update for {now_minus(case, now)} min. "
                           f"What has happened so far:", order_id)
        for line in history:
            print(f"         - {line}")
        schedule_reminder(case, now)

    elif action == "close":
        cancel_pending_draft(case, now, "superseded by delivery")
        queue_message(case, decision["message"], now)
        close_open_tasks(case, now)
        if case["reminder_at"]:
            log(now, "ACTION", f"Cancelled reminder that was due at {case['reminder_at']}",
                order_id)
            case["reminder_at"] = None
        case["status"] = "closed"
        log(now, "ACTION", f"Closed case {order_id}", order_id)


def now_minus(case, now):
    return to_minutes(now) - to_minutes(case["last_update"])


# ---------------------------------------------------------------------------
# EXIT POINTS: actions that leave the system
# ---------------------------------------------------------------------------
def handoff(case, owner, now):
    """Assign the case to one human owner. One owner means no double replies."""
    case["owner"] = owner
    case["handoffs"] += 1
    log(now, "HANDOFF", f"{case['order_id']} owned by {owner} "
                        f"(handoffs: {case['handoffs']})", case["order_id"])


def queue_message(case, text, now):
    """Customer messages never go out directly; they wait for the owner's approval."""
    cancel_pending_draft(case, now, "replaced by a newer draft")
    msg = {
        "id": f"MSG-{len(approval_queue) + 1}",
        "order_id": case["order_id"],
        "text": text,
        "status": "pending_approval",
        "approver": case["owner"],
        "created_at": now,
    }
    approval_queue.append(msg)
    case["pending_draft_id"] = msg["id"]
    log(now, "ACTION", f"Queued {msg['id']} for approval by {case['owner']}: \"{text}\"",
        case["order_id"])


def approve_message(msg_id, now):
    """Called when the support lead approves. This is where WhatsApp would be called."""
    for msg in approval_queue:
        if msg["id"] == msg_id and msg["status"] == "pending_approval":
            msg["status"] = "sent"
            cases[msg["order_id"]]["pending_draft_id"] = None
            log(now, "ACTION", f"{msg_id} approved and sent via WhatsApp (stub)",
                msg["order_id"])


def cancel_pending_draft(case, now, why):
    """An unsent draft is cancelled when something newer makes it outdated."""
    for msg in approval_queue:
        if msg["id"] == case["pending_draft_id"] and msg["status"] == "pending_approval":
            msg["status"] = "cancelled"
            log(now, "ACTION", f"Cancelled unsent {msg['id']} ({why})", case["order_id"])
    case["pending_draft_id"] = None


def create_task(case, text, now):
    tasks.append({"order_id": case["order_id"], "task": text,
                  "owner": case["owner"], "status": "open"})
    log(now, "ACTION", f"Task for {case['owner']}: {text}", case["order_id"])


def close_open_tasks(case, now):
    for task in tasks:
        if task["order_id"] == case["order_id"] and task["status"] == "open":
            task["status"] = "done"
            log(now, "ACTION", f"Closed task: {task['task']}", case["order_id"])


def schedule_reminder(case, now):
    case["reminder_at"] = add_minutes(now, REMINDER_AFTER_MINUTES)
    log(now, "ACTION", f"Reminder for {case['owner']} scheduled at {case['reminder_at']} "
                       "if nothing changes", case["order_id"])
