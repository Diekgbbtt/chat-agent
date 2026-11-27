"""The open-weight LLM (Stage 3): loaded once at startup and shared by all chatrooms.

Calls from different chatrooms that arrive together are generated in one batch, so many rooms cost
little more than one. A call whose reply deadline has passed is dropped instead of computed.
"""

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

from agent.deadline import DEADLINE

log = logging.getLogger("agent.llm")

BATCH_WAIT_S = 0.05  # how long the first call waits for others to join its batch


class Expired(TimeoutError):
    """The user already got the time-out reply, so this call is not worth computing."""


@dataclass
class _Call:
    prompt: str
    max_new_tokens: int
    deadline: Optional[float]
    done: threading.Event = field(default_factory=threading.Event)
    reply: str = ""
    error: Optional[BaseException] = None


class LLM:
    def __init__(self, name: str, four_bit: bool = False, max_batch: int = 8):
        self.tok = AutoTokenizer.from_pretrained(name, padding_side="left")
        if self.tok.pad_token is None:
            self.tok.pad_token = self.tok.eos_token
        if four_bit:  # small local GPU
            options = {"quantization_config": BitsAndBytesConfig(load_in_4bit=True,
                                                                 bnb_4bit_compute_dtype=torch.float16)}
        else:  # Nuvolos T4: fp16 (the T4 has no bf16)
            options = {"dtype": torch.float16 if torch.cuda.is_available() else torch.float32}
        device_map = "auto"
        if not torch.cuda.is_available() and torch.backends.mps.is_available():
            # accelerate under-estimates free unified memory on macOS and would
            # offload modules to the CPU, which 4-bit bitsandbytes forbids
            device_map = {"": "mps"}
        self.model = AutoModelForCausalLM.from_pretrained(name, device_map=device_map, **options)
        self.max_batch = max_batch
        self._calls: "queue.Queue[_Call]" = queue.Queue()
        threading.Thread(target=self._serve, name="llm", daemon=True).start()

    def chat(self, messages: List[Dict[str, str]], max_new_tokens: int = 200) -> str:
        """The assistant's reply to a list of {"role": ..., "content": ...} messages."""
        call = _Call(self.tok.apply_chat_template(messages, add_generation_prompt=True, tokenize=False),
                     max_new_tokens, DEADLINE.get())
        if _expired(call):
            raise Expired()
        self._calls.put(call)
        call.done.wait()
        if call.error is not None:
            raise call.error
        return call.reply

    def warm_up(self, messages: List[Dict[str, str]]) -> None:
        """One generation at startup: CUDA kernels and memory are set up before the first user waits."""
        start = time.monotonic()
        self.chat(messages, max_new_tokens=8)
        print(f"LLM warm-up done in {time.monotonic() - start:.1f} s", flush=True)

    def _serve(self) -> None:
        while True:
            calls = [self._calls.get()]
            time.sleep(BATCH_WAIT_S)
            while len(calls) < self.max_batch and not self._calls.empty():
                calls.append(self._calls.get())
            live = []
            for call in calls:
                if _expired(call):
                    call.error = Expired()
                    call.done.set()
                else:
                    live.append(call)
            if live:
                log.debug("llm batch: %d call(s), %d expired dropped", len(live), len(calls) - len(live))
                self._generate(live)

    def _generate(self, calls: List[_Call]) -> None:
        try:
            for call in calls:
                log.debug("llm prompt: %s", call.prompt)
            inputs = self.tok([c.prompt for c in calls], return_tensors="pt", padding=True,
                              add_special_tokens=False).to(self.model.device)
            with torch.inference_mode():
                output = self.model.generate(**inputs, max_new_tokens=max(c.max_new_tokens for c in calls),
                                             do_sample=False, pad_token_id=self.tok.pad_token_id)
            start = inputs["input_ids"].shape[1]
            for call, row in zip(calls, output):
                call.reply = self.tok.decode(row[start:start + call.max_new_tokens], skip_special_tokens=True).strip()
                log.debug("llm completion: %s", call.reply)
        except Exception as e:  # noqa: BLE001 - every waiting caller gets the error
            for call in calls:
                call.error = e
        for call in calls:
            call.done.set()


def _expired(call: _Call) -> bool:
    return call.deadline is not None and time.monotonic() > call.deadline
