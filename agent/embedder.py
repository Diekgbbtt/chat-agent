"""The pinned bge embedder (bge-base-en-v1.5 by default): chunks plain, questions with the model's instruction.

The vector database lane embeds chunks without the instruction prefix; questions embed with it.
One instance per process, shared by all chatrooms, like the LLM.
"""

QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "


class BgeEmbedder:
    """Loads once at startup; the heavy imports happen inside, so tests never pay for them."""

    def __init__(self, model_name: str, revision: str = ""):
        from sentence_transformers import SentenceTransformer  # heavy import: only when embedding really starts
        self.model = SentenceTransformer(model_name, revision=revision or None)

    def embed(self, text: str) -> list:
        """The unit-normalized vector for one text, ready for cosine or inner-product search."""
        vector = self.model.encode([QUERY_INSTRUCTION + text], normalize_embeddings=True)[0]
        return [float(x) for x in vector]

    def embed_passages(self, texts: list) -> list:
        """Unit-normalized vectors for document chunks: no instruction prefix (build time)."""
        return [[float(x) for x in v] for v in self.model.encode(texts, normalize_embeddings=True, batch_size=64)]
