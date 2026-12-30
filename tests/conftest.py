import pytest

from settings import Settings


@pytest.fixture
def settings(tmp_path):
    """No .env, no keys, and a cache that lasts one test."""
    return Settings(
        _env_file=None,
        gemini_api_key=None,
        tavily_api_key=None,
        langfuse_public_key=None,
        rag_api_url="",
        cache_dir=tmp_path / "cache",
        data_dir=tmp_path / "data",
        domain_delay_s=0,
    )
