"""Budgeted decision policies for a small, fixed research action space."""
import json
import os
from urllib.request import Request, urlopen


def next_action(actions, observations, model=None):
    if not model:
        return actions[0], "Fixed grid order", {}
    prompt = dict(task="Select the next factor experiment that tests a competing explanation. "
                  "Stop when another experiment adds little information. Answer as a JSON object "
                  "with action (one of the supplied strings) and reason (one sentence).",
                  actions=[*actions, "stop"], completed=observations)
    payload = dict(model=model, input=json.dumps(prompt), max_output_tokens=1024,
                   text={"format":{"type":"json_object"}})
    base = os.environ.get("ACRE_API_BASE", "https://api.openai.com/v1")
    request = Request(base.rstrip("/")+"/responses", data=json.dumps(payload).encode(),
                      headers={"Content-Type":"application/json",
                               "Authorization":"Bearer "+os.environ["OPENAI_API_KEY"]})
    with urlopen(request, timeout=120) as response:
        reply = json.load(response)
    content = "".join(part["text"] for item in reply.get("output", [])
                      for part in item.get("content", []) if part.get("type")=="output_text")
    return content, reply.get("id"), reply.get("usage") or {}
