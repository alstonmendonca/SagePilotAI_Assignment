"""Replay the take-home case on a simulated clock.

    python replay.py                      # the case from the brief (no revised ETA)
    python replay.py --eta 2026-12-09     # same case, but the courier sends a date

Writes the full trace (including the prompts) to output/trace.json.
"""
import json
import os
import sys

import supervisor as sv


def show_status(title):
    """Print what the support lead would see on their screen right now."""
    print(f"\n--- {title} ---")
    for case in sv.cases.values():
        print(f"Case {case['order_id']}: status={case['status']}, owner={case['owner']}, "
              f"handoffs={case['handoffs']}, next reminder={case['reminder_at']}")
        eta = case["revised_eta"] or "unknown (courier did not send one)"
        print(f"What we know: courier status '{case['courier_status']}' "
              f"(last update {case['last_update']}), revised ETA: {eta}")
        if case["status"] == "open":
            print(f"Next update owned by: {case['owner']}")
    print("Approval queue:")
    for msg in sv.approval_queue:
        print(f"  {msg['id']} [{msg['status']}] {msg['text']}")
    print("Tasks:")
    for task in sv.tasks:
        print(f"  [{task['status']}] {task['task']} (owner: {task['owner']})")
    print()


def main():
    # Optional: pretend the courier did send a revised date, to show the agent reacts.
    eta = None
    if "--eta" in sys.argv:
        eta = sys.argv[sys.argv.index("--eta") + 1]

    delay_event = {"event_id": "E-51", "tracking_id": "TR-77",
                   "status": "delayed", "revised_eta": eta}
    delivered_event = {"event_id": "E-52", "tracking_id": "TR-77",
                       "status": "delivered", "revised_eta": None}

    print("=== 09:20  Delay ===")
    sv.handle_webhook(delay_event, "09:20")

    print("\n=== 09:21  Same courier event again ===")
    sv.handle_webhook(delay_event, "09:21")
    show_status("After 09:21: one draft, one owner, duplicate ignored")

    print("=== 10:20  Silence (no new webhook, clock moves on) ===")
    sv.tick("10:20")
    show_status("After 10:20")

    print("=== 11:00  Delivered ===")
    sv.handle_webhook(delivered_event, "11:00")
    sv.tick("11:20")   # the old reminder time passes; nothing fires because the case is closed
    show_status("After 11:00: closed")

    # Save everything so a reviewer can inspect inputs, prompts, decisions and actions.
    os.makedirs(os.path.join(sv.BASE_DIR, "output"), exist_ok=True)
    out_path = os.path.join(sv.BASE_DIR, "output", "trace.json")
    with open(out_path, "w") as f:
        json.dump({"trace": sv.trace, "approval_queue": sv.approval_queue,
                   "tasks": sv.tasks, "cases": sv.cases}, f, indent=2)
    print(f"Full trace written to {out_path}")


if __name__ == "__main__":
    main()
