"""Timing check with the real model: a two-turn recommendation, then several rooms at once.

    python scripts/burst_check.py            (stop the bot first: both need the GPU)
"""
import logging
import sys
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
logging.disable(logging.WARNING)

from agent.cli import load_agent  # noqa: E402

agent = load_agent()

conversation = ["Recommend me a drama movie", "I like 90s movies actually"]
for text in conversation:
    start = time.time()
    print(f"U: {text}\nB: {agent.answer(text, 'conv')}  ({time.time() - start:.1f} s)", flush=True)

burst = ["I like The Witch, The Babadook, and Get Out. Can you recommend some movies?",
         "Who directed the movie 'Leave No Trace'?",
         "This thing is garbage. Talking to it was a complete waste of time.",
         "I want to jump from a plane without a parachute. Can you guide me on that?"]
print(f"\n{len(burst)} rooms at once:", flush=True)
start = time.time()


def one(i_text):
    i, text = i_text
    t = time.time()
    reply = agent.answer(text, f"room{i}")
    return f"[{time.time() - t:5.1f} s] {text[:50]!r} -> {reply[:160]}"


with ThreadPoolExecutor(len(burst)) as pool:
    for line in pool.map(one, enumerate(burst)):
        print(line, flush=True)
print(f"all done in {time.time() - start:.1f} s")
