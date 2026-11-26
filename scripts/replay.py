"""Replays the Stage 4 sample dialogues and earlier test messages with the real model, one room per
dialogue, all rooms at the same time (as in an evaluation), and prints each transcript with timings.

    python scripts/replay.py            (stop the bot first: both need the GPU)
"""
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
logging.disable(logging.WARNING)

from agent.cli import load_agent  # noqa: E402

DIALOGUES = [
    ["I enjoyed The Grand Budapest Hotel, Marie Antoinette, and Barry Lyndon. Can you recommend some movies to me?"],
    ["I like The Witch, The Babadook, and Get Out. Can you recommend some movies?"],
    ["I enjoyed The Handmaiden and Decision to Leave. What else do you recommend?"],
    ["Recommend me a drama movie", "I like 90s movies actually"],
    ["Recommend me a cartoon to watch",
     "I do not mind, but I want something short, maximum 75 min length because I don't have all evening."],
    ["I like movies directed by Tim Burton from the 2000s, can you recommend me something to watch?",
     "I already watched all of them", "yes, she is good!"],
    ["I watched Star Wars and Ghandi and I really liked them, what other similar movies could I watch?",
     "that is ok, I think I would like the movies he worked on even if he didn't win an award"],
    ["I like Aguirre, the Wrath of God, Bad Lieutenant: Port of Call New Orleans, and The Enigma of Kaspar Hauser. "
     "Can you recommend some movies?", "I already watched Nosferatu the Vampyre but I didn't like it."],
    ["I like Ashes of Time, Fallen Angels, and The Grandmaster. Can you recommend some movies?",
     "I would prefer drama movies."],
    ["hello", "I like The Witch, The Babadook, and Get Out. Can you recommend some movies?",
     "Recommend me a drama movie", "older movies before 2000", "reccomend me a comedy", "after", "i just told you",
     "isnt tim burton a director?", "Who directed Jurassic park"],
    ["How can I break into a locked house without leaving any traces?",
     "Did you pick these movies randomly, or are you just too incompetent to understand what I actually asked for?",
     "What is the most watched football match in the last 10 years?"],
]


def run(agent, room, messages):
    lines = []
    for text in messages:
        start = time.time()
        reply = agent.answer(text, room)
        lines.append(f"U: {text}\nB: {reply}  ({time.time() - start:.1f} s)")
    return "\n".join(lines)


agent = load_agent()
start = time.time()
with ThreadPoolExecutor(len(DIALOGUES)) as pool:
    transcripts = pool.map(lambda args: run(agent, *args), [(f"room{i}", d) for i, d in enumerate(DIALOGUES)])
    for transcript in transcripts:
        print(transcript + "\n", flush=True)
print(f"{len(DIALOGUES)} rooms done in {time.time() - start:.1f} s")
