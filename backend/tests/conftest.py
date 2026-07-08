import pytest


@pytest.fixture(autouse=True)
def isolate_model_env(monkeypatch):
    for name in (
        "MODEL_PROVIDER",
        "MODEL_API_KEY",
        "MODEL_BASE_URL",
        "EMBEDDING_MODEL",
        "EMBEDDING_DIMENSION",
        "LLM_MODEL",
        "VISION_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
