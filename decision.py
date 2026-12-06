"""The "agent": decides the next action for an order.

In production this would be an LLM call. For the pilot it is an offline stub:
plain rules that follow the same prompt and return the same JSON shape.
To swap in a real LLM, replace decide() with a call that sends
build_prompt(facts) and parses the JSON reply. Nothing else has to change.
"""

# What we WOULD send to a real LLM. Reviewers can read exactly how decisions are made.
PROMPT_TEMPLATE = """You supervise late-delivery cases for a retail brand.
Facts:
- order_id: {order_id}
- courier status: {status}
- revised ETA: {eta}
- case owner: {owner}
- draft waiting for approval: {has_draft}
- minutes since last courier update: {minutes_silent}

Rules:
- Never invent a delivery date. If the ETA is missing, say we are checking.
- Every customer message needs the owner's approval before it is sent.
- If the case is silent for 60+ minutes, remind the owner with the history.
- If delivered, close the case and replace any unsent draft.

Reply as JSON: {{"action": ..., "message": ..., "reason": ...}}
"""


def build_prompt(facts):
    """Fill the prompt with the facts (this is what an LLM would receive)."""
    return PROMPT_TEMPLATE.format(**facts)


def decide(facts):
    """Offline stand-in for the LLM. Input: facts dict. Output: decision dict."""
    status = facts["status"]
    eta = facts["eta"]
    order_id = facts["order_id"]

    if status == "delivered":
        return {
            "action": "close",
            "message": f"Hi! Your order {order_id} has been delivered. "
                       "Thanks for your patience.",
            "reason": "Courier confirmed delivery",
        }

    if status == "delayed" and eta is None:
        return {
            "action": "draft_and_request_eta",
            "message": f"Hi, your order {order_id} is running late. "
                       "We're checking with the courier and will update you "
                       "within 2 hours.",
            "reason": "Delayed with no revised ETA, so we do not invent a date",
        }

    if status == "delayed":
        return {
            "action": "draft",
            "message": f"Hi, your order {order_id} is running late. "
                       f"The new expected delivery date is {eta}.",
            "reason": "Delayed with a revised ETA from the courier",
        }

    if status == "silent" and facts["minutes_silent"] >= 60:
        return {
            "action": "remind_owner",
            "message": None,
            "reason": f"No courier update for {facts['minutes_silent']} minutes",
        }

    return {"action": "none", "message": None, "reason": "Nothing to do"}
