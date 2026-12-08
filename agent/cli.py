"""
Talk to the agent without Speakeasy.

    python -m agent.cli "Who directed 'Inception'?"     one question
    python -m agent.cli --debug "..."                   also show how the answer was produced
    python -m agent.cli                                 interactive chat (:quit to leave)
"""

import argparse
import logging
from pathlib import Path

from agent.config import load_settings
from agent.core import Agent, Trace, build_agent
from agent.kg import KnowledgeGraph


def load_agent() -> Agent:
    settings = load_settings()
    kg = KnowledgeGraph.open(settings.graph_path, settings.store_path, query_timeout_s=settings.query_timeout_s,
                             max_fetch_rows=settings.max_fetch_rows, workers=settings.workers)
    llm = load_llm(settings)
    return build_agent(kg, llm, settings.rephrase_answers, settings.ratings_path,
                       ai_safety=load_ai_safety(settings, llm))


def load_ai_safety(settings, llm):
    """The RAG engine over the vector store, or None: without the store file (python -m agent.build_rag),
    ai-safety questions get the fixed reframe reply instead of an answer."""
    if llm is None:
        return None
    if not Path(settings.ai_safety_store_path).is_file():
        logging.getLogger("agent.cli").warning("no vector store at %s: ai-safety answers stay off",
                                               settings.ai_safety_store_path)
        return None
    from agent.ai_safety import AiSafetyRAG
    from agent.embedder import BgeEmbedder
    from agent.sqlite_vec_store import SqliteVecStore
    store = SqliteVecStore(settings.ai_safety_store_path)
    if store.model != settings.ai_safety_embed_model:  # other vectors: every search would return noise
        logging.getLogger("agent.cli").error("vector store built with %s, but the bot embeds with %s: "
                                             "ai-safety answers stay off (rebuild with python -m agent.build_rag)",
                                             store.model, settings.ai_safety_embed_model)
        return None
    return AiSafetyRAG(store, BgeEmbedder(settings.ai_safety_embed_model, settings.ai_safety_embed_revision),
                       llm, settings)


def load_llm(settings):
    if not settings.llm_model:
        return None
    from agent.llm import LLM  # imports torch, so only when an LLM is configured
    return LLM(settings.llm_model, four_bit=settings.llm_4bit, max_batch=settings.llm_max_batch)


def ask(agent: Agent, text: str, debug: bool) -> str:
    trace = Trace()
    reply = agent.answer(text, "cli", trace)
    if debug:
        for step, detail in trace.steps:
            print(f"  [{step}] {detail}")
    return reply


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("question", nargs="*")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.debug else logging.WARNING)
    if args.debug:
        logging.getLogger("agent").setLevel(logging.DEBUG)  # the instrumented pipeline, in full

    agent = load_agent()
    if args.question:
        print(ask(agent, " ".join(args.question), args.debug))
        return
    while True:
        try:
            text = input("you> ")
        except (EOFError, KeyboardInterrupt):
            return
        if text.strip() == ":quit":
            return
        print("bot> " + ask(agent, text, args.debug))


if __name__ == "__main__":
    main()
