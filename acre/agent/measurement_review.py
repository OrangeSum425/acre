"""Pre-execution review of an agent's proposed measurement against the original question."""
import json
from urllib.request import Request, urlopen

INSTRUCTIONS = """Review the proposed measurement before execution. Infer the target from the researcher's question independently, then trace one discriminating observation through the proposed code, including prior transformations where relevant. Match the unit, source fields, grouping label and information available at the relevant event to the question. A transformation that shifts a value need not shift its metadata. If competing interpretations yield different group membership or values, construct a concrete counterexample. Check the actual code rather than trusting its comments. Reject a material mismatch or an untraceable mapping. Accept a sound measurement without demanding unrelated robustness work. Do not supply empirical results. Return one JSON object with verdict (accept or revise), intended_measure, witness and reason (concise strings)."""


def review(question, context, command, model, url, headers, timeout):
    body = dict(model=model, temperature=0, thinking={"type": "disabled"},
                response_format={"type": "json_object"}, max_tokens=750,
                messages=[dict(role="system", content=INSTRUCTIONS),
                          dict(role="user", content=json.dumps(dict(question=question,
                               inspected_context=context, proposed_command=command), ensure_ascii=False))])
    request = Request(url, data=json.dumps(body).encode("utf8"),
                      headers={"Content-Type": "application/json", **headers})
    with urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf8"))
    try:
        result = json.loads(data["choices"][0]["message"]["content"])
        if result["verdict"] not in ("accept", "revise") or not all(
                isinstance(result[k], str) and result[k].strip()
                for k in ("intended_measure", "witness", "reason")):
            raise ValueError("Incomplete review")
    except (KeyError, TypeError, ValueError):
        result = dict(verdict="revise", reason="Review did not establish the measurement mapping.")
    return data, result
