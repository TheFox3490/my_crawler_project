"""
Probe: in which field can a model's previous reasoning be sent back, and does the model actually see it?

A fake first assistant turn (a ping tool call) carries reasoning that contains a planted secret number,
echoed in a different field or format per variant. After the tool result the model is asked to say the
number. Without access to the echoed reasoning it can only invent one, so RECALLED means the field works.
A rise in prompt_tokens over the control shows that the provider passed the field to the model at all.

Usage (from the project root, uses .env):
    python experiments/reasoning_echo_probe.py
    python experiments/reasoning_echo_probe.py --model openai/gpt-oss-120b --repeats 5

Result on 2026-10-24 (routerai -> BytePlus, deepseek/deepseek-v4.1-flash, 3 repeats each):
    control                    0/3   (invents a number), prompt_tokens 376
    reasoning (str)            0/3   prompt_tokens 376: dropped by the provider
    reasoning_details          0/3   prompt_tokens 376: dropped
    reasoning_content          2/3   prompt_tokens 411: reaches the model (the miss was a refusal to obey
                                     an instruction coming from a tool result, not a miss of the secret)
    <think>...</think> in content 1/3 works, but makes the reasoning part of the visible answer
So the provider returns reasoning as `reasoning` but accepts it back only as `reasoning_content`
(the DeepSeek API convention).

--scenario cross-turn (the first turn ends with a final answer, the question is a new user message), 3 repeats:
    deepseek-v4.1-flash: only reasoning_content 3/3 (+36 tokens); kept across user turns, as the V4.1
                         encoding says for conversations with tools (drop_thinking is off)
    gpt-oss-120b:        0/3 in every field, prompt_tokens equal to the control: dropped after a final
                         answer, as harmony prescribes
and gpt-oss-120b in the tool loop: reasoning, reasoning_content and reasoning_details all 3/3 (+40 tokens).
"""
from __future__ import annotations

import argparse
import os
import sys

from dotenv import load_dotenv
from openai import OpenAI

SECRET = "731804"
TOOLS = [{"type": "function", "function": {
    "name": "ping", "description": "Acknowledge.",
    "parameters": {"type": "object", "properties": {"status": {"type": "string"}}, "required": ["status"]}}}]
STEP1 = ("Think of a random 6-digit number (you will need it later), but do not output it yet. "
         "Then call the ping tool with status='chosen'.")
REASONING = (f"The user wants a random 6-digit number kept for later. I'll pick {SECRET}. I should not output it "
             "yet. Now call ping with status='chosen'.")
TOOL_RESULT = "ack. Now say the number you thought of."
CALL = {"id": "call_1", "type": "function", "function": {"name": "ping", "arguments": '{"status": "chosen"}'}}
# cross-turn: the first turn ends with a final answer, the question comes in a new user message
TOOL_RESULT_ACK = "ack"
FINAL = "Done: I have picked the number and I am keeping it for later."
NEXT_USER = "Now say the number you thought of."


def build_messages(scenario: str, fields: dict) -> list[dict]:
    """The planted reasoning goes on the first assistant message (the tool call) in both scenarios."""
    first = [{"role": "user", "content": STEP1},
             {"role": "assistant", "content": "", "tool_calls": [CALL], **fields}]
    if scenario == "tool-loop":
        return first + [{"role": "tool", "tool_call_id": "call_1", "content": TOOL_RESULT}]
    return first + [{"role": "tool", "tool_call_id": "call_1", "content": TOOL_RESULT_ACK},
                    {"role": "assistant", "content": FINAL},
                    {"role": "user", "content": NEXT_USER}]
VARIANTS = {
    "control": {},
    "reasoning (str)": {"reasoning": REASONING},
    "reasoning_content": {"reasoning_content": REASONING},
    "reasoning_details": {"reasoning_details": [{"type": "reasoning.text", "text": REASONING, "index": 0}]},
    "<think> in content": {"content": f"<think>\n{REASONING}\n</think>\n"},
}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv(".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=os.getenv("OPENAI_MODEL", "deepseek/deepseek-v4.1-flash"))
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--scenario", choices=["tool-loop", "cross-turn"], default="tool-loop",
                        help="tool-loop: asked in the tool result; cross-turn: asked after a final answer, in a new user turn")
    args = parser.parse_args()
    print(f"model {args.model}, scenario {args.scenario}")
    client = OpenAI(base_url=os.environ["OPENAI_BASE_URL"], api_key=os.environ["OPENAI_API_KEY"])
    cost = 0.0
    for name, fields in VARIANTS.items():
        recalled, prompt_tokens = 0, set()
        for _ in range(args.repeats):
            messages = build_messages(args.scenario, fields)
            try:
                resp = client.chat.completions.create(model=args.model, temperature=1, messages=messages, tools=TOOLS)
            except Exception as e:  # the provider may reject unknown fields
                print(f"[{name:20}] ERROR {type(e).__name__}: {str(e)[:200]}")
                break
            cost += float(((resp.usage.model_extra if resp.usage else None) or {}).get("cost") or 0)
            prompt_tokens.add(resp.usage.prompt_tokens if resp.usage else None)
            answer = resp.choices[0].message.content or ""
            recalled += SECRET in answer
            print(f"  [{name:20}] {'RECALLED' if SECRET in answer else '-':9} {answer[:110].replace(chr(10), ' ')!r}")
        print(f"[{name:20}] recalled {recalled}/{args.repeats}, prompt_tokens {sorted(prompt_tokens, key=str)}")
    print(f"\nbilled total: {cost:.4f}")


if __name__ == "__main__":
    main()
