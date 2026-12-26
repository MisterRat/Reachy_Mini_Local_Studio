"""AI models that take no pictures: found out from the server's answer, and remembered."""

import pytest

from reachy_studio.config import Config
from reachy_studio.speech import refuses_pictures

PICTURE = {"role": "user", "content": [{"type": "text", "text": "what is this"},
                                       {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}]}


def _chats(fakes):
    return [x["body"] for x in fakes.LLM_REQUESTS if x["path"] == "/v1/chat/completions"]


@pytest.mark.parametrize("model", ["text-only", "plain-text"])
def test_a_model_that_cannot_see_is_remembered(local, config, fakes, model):
    before = len(_chats(fakes))
    r = local.post("/api/chat", json={"model": model, "messages": [PICTURE]})
    assert r.status_code == 200 and r.json()["textOnly"] is True
    assert "what is this" in r.json()["choices"][0]["message"]["content"]
    assert len(_chats(fakes)) == before + 2  # with the picture, then without
    # The next one goes out without the picture at once, also after a restart of Studio.
    assert local.post("/api/chat", json={"model": model, "messages": [PICTURE]}).json()["textOnly"] is True
    assert len(_chats(fakes)) == before + 3
    assert isinstance(_chats(fakes)[-1]["messages"][0]["content"], str)
    again = Config(folder=config.folder, use_keyring=False)
    assert again.settings.text_only_models == {config.settings.llm_base_url: [model]}
    assert local.get("/api/config").json()["llm"]["textOnly"] == [model]
    # Another model, or the same name on another server, still gets pictures.
    r = local.post("/api/chat", json={"model": "fake-vision", "messages": [PICTURE]})
    assert r.json()["textOnly"] is False and isinstance(_chats(fakes)[-1]["messages"][0]["content"], list)
    # "Try pictures again" forgets it.
    assert local.post("/api/models/pictures", json={"model": model}).json() == {"textOnly": []}
    assert config.settings.text_only_models == {}


def test_a_passing_error_is_not_remembered(local, config):
    r = local.post("/api/chat", json={"model": "bad-day", "messages": [PICTURE]})
    assert r.status_code == 200
    assert r.json()["pictureSkipped"] is True and r.json()["textOnly"] is False
    assert config.settings.text_only_models == {}


def test_which_errors_mean_that_a_model_cannot_see():
    for text in ("Multimodal data provided, but model does not support multimodal requests.",
                 "expected string or bytes-like object, got 'list'",
                 "image input is not supported - hint: if this is unexpected, you may need to provide the mmproj",
                 "No endpoints found that support image input",
                 "example-model is not a multimodal model",
                 "At most 0 image(s) may be provided in one request."):
        assert refuses_pictures(text), text
    for text in ("The image is too large. Images over 20 MB are not supported.", "Unsupported image format",
                 "Internal server error", "The model is overloaded", "context length exceeded"):
        assert not refuses_pictures(text), text
