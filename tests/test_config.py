import os

from agent.config import load_dotenv, parse_dotenv


def test_parse_dotenv():
    text = """
# comment
export BOT_USERNAME='my_group'
BOT_PASSWORD="p@ss word!"
GRAPH_PATH=/data/graph.nt
not a pair
"""
    assert parse_dotenv(text) == {
        "BOT_USERNAME": "my_group",
        "BOT_PASSWORD": "p@ss word!",
        "GRAPH_PATH": "/data/graph.nt",
    }


def test_real_environment_wins(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("ATAI_TEST_A=from_file\nATAI_TEST_B=from_file\n")
    monkeypatch.setenv("ATAI_TEST_A", "from_env")
    monkeypatch.delenv("ATAI_TEST_B", raising=False)
    load_dotenv([env, tmp_path / "missing.env"])
    assert os.environ["ATAI_TEST_A"] == "from_env"
    assert os.environ["ATAI_TEST_B"] == "from_file"
    monkeypatch.delenv("ATAI_TEST_B")


def test_ai_safety_settings_carry_the_agreed_defaults(monkeypatch):
    for name in [n for n in os.environ if n.startswith("AI_SAFETY_")]:
        monkeypatch.delenv(name)
    from agent.config import load_settings
    s = load_settings()
    assert s.ai_safety_db_dsn == ""  # "" = the store is not provisioned yet
    assert s.ai_safety_embed_model == "BAAI/bge-small-en-v1.5"
    assert s.ai_safety_top_k == 8
    assert (s.ai_safety_bar, s.ai_safety_bar_step, s.ai_safety_floor) == (0.70, 0.10, 0.10)
    assert s.ai_safety_budget == 1.5
    assert s.ai_safety_candidates == 24
    assert (s.ai_safety_script_bar, s.ai_safety_script_cap) == (0.70, 2)
    assert (s.ai_safety_hnsw_m, s.ai_safety_hnsw_ef_construction, s.ai_safety_hnsw_ef_search) == (16, 64, 40)


def test_ai_safety_settings_accept_environment_overrides(monkeypatch):
    monkeypatch.setenv("AI_SAFETY_TOP_K", "6")
    monkeypatch.setenv("AI_SAFETY_DB_DSN", "postgresql://u:p@localhost/rag")
    from agent.config import load_settings
    s = load_settings()
    assert s.ai_safety_top_k == 6
    assert s.ai_safety_db_dsn == "postgresql://u:p@localhost/rag"
