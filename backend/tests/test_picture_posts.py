"""Photo and carousel posts, driven through the real yt-dlp machinery with canned Instagram responses."""

import base64
import datetime as dt
import io
import json
import sys
from pathlib import Path

import pytest
from yt_dlp.utils import ExtractorError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import downloader, extractor, processing
from services.instagram_pictures import InstagramIE, PicturePost, picture_post_from_media
from test_knowledge_items import FakeSupabase

URL = "https://www.instagram.com/reel/DAbCdEfGhIj/"
JPEG = b"\xff\xd8\xff\xe0fake-jpeg-"
COOKIES = ("# Netscape HTTP Cookie File\n"
           ".instagram.com\tTRUE\t/\tTRUE\t4102444800\tsessionid\tPRIVATE_VALUE\n")


def _photo(name="photo", widths=(1440, 1080, 640)):
    """Largest first, then a square crop, as Instagram sends them. Logged out, widths are None."""
    urls = [f"{name}-{n}" for n in range(len(widths))] + [f"{name}-crop"]
    return {"media_type": 1, "image_versions2": {"candidates": [
        {"url": f"https://cdn.example/{url}.jpg", "width": w} for url, w in zip(urls, [*widths, widths[-1]])]}}


def _video(name="clip", has_audio=True):
    return {**_photo(name), "media_type": 2, "has_audio": has_audio,
            "video_versions": [{"url": f"https://cdn.example/{name}.mp4", "width": 720, "height": 1280}]}


def _post(*slides, **extra):
    media = {"pk": "3500000000000000000", "taken_at": 1767312000, "caption": {"text": " Try ruflo "},
             "user": {"username": "someone", "pk": "1"}, **extra}
    return {**media, **slides[0]} if len(slides) == 1 else {**media, "carousel_media": list(slides)}


# --- detection ---------------------------------------------------------------

@pytest.mark.parametrize("media, expected", [
    (_post(_photo()), ["photo-0"]),
    (_post(_photo(widths=(None, None))), ["photo-0"]),
    (_post(_photo(widths=(2160, 1080, 640))), ["photo-1"]),
    (_post(_photo("one"), _photo("two")), ["one-0", "two-0"]),
    (_post(_video("clip"), _photo("two")), ["clip-0", "two-0"]),
    (_post(_video("a", has_audio=False), _video("b", has_audio=False)), ["a-0", "b-0"]),
])
def test_full_pictures_found_in_slide_order(media, expected):
    post = picture_post_from_media(media)
    assert post.image_urls == [f"https://cdn.example/{name}.jpg" for name in expected]
    assert post.caption == "Try ruflo" and post.post_date == dt.date(2026, 1, 2)


@pytest.mark.parametrize("media", [_post(_video()), _post(_video("a", has_audio=False), _video("b")), _post({}), _post({}, caption=None)])
def test_posts_without_pictures_stay_on_the_audio_pipeline(media):
    assert picture_post_from_media(media) is None


# --- download through real yt-dlp ----------------------------------------------

@pytest.fixture
def instagram(monkeypatch, tmp_path):
    """Serve canned Instagram JSON and CDN bytes; nothing reaches the network."""
    monkeypatch.setattr(downloader.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(downloader.settings, "instagram_cookies_b64", "")
    state = {"logged_in": None, "public": None, "images": {}, "requested": []}

    def fake_json(self, url, video_id, *args, **kwargs):
        if "/info/" in url:
            if not state["logged_in"]:
                raise ExtractorError("Failed to parse JSON")  # what a rejected login looks like
            return {"items": [state["logged_in"]]}
        if url.endswith("/api/graphql"):
            return {"data": {"xig_polaris_media": {"if_not_gated_logged_out": state["public"]}}}
        return {"status": "ok"}

    def fake_urlopen(self, request):
        state["requested"].append(request.url)
        return io.BytesIO(state["images"].get(request.url, JPEG + request.url.encode()))

    builtin = InstagramIE.__mro__[1]
    monkeypatch.setattr(builtin, "_download_json", fake_json)
    monkeypatch.setattr(builtin, "_download_webpage", lambda *a, **kw: '["LSD",[],{"token":"x"}')
    monkeypatch.setattr(downloader.YoutubeDL, "urlopen", fake_urlopen)
    return state


@pytest.mark.parametrize("login", ["accepted", "rejected", "none"])
@pytest.mark.parametrize("slides", [1, 2])
def test_picture_post_is_downloaded(instagram, monkeypatch, tmp_path, login, slides):
    if login != "none":
        monkeypatch.setattr(downloader.settings, "instagram_cookies_b64", base64.b64encode(COOKIES.encode()).decode())
    instagram["logged_in" if login == "accepted" else "public"] = _post(*[_photo("one"), _photo("two")][:slides])

    with pytest.raises(PicturePost) as caught:
        downloader.download_reel_audio(URL)

    post = caught.value
    assert post.caption == "Try ruflo" and post.post_date == dt.date(2026, 1, 2)
    assert len(post.image_paths) == len(instagram["requested"]) == slides
    for path, url in zip(post.image_paths, instagram["requested"]):
        assert Path(path).read_bytes() == JPEG + url.encode()
    downloader.cleanup_reel_audio(post.image_paths[0])
    assert list(tmp_path.iterdir()) == []


def test_non_image_response_fails_the_post_and_leaves_nothing(instagram, tmp_path):
    instagram["public"] = _post(_photo("one"), _photo("two"))
    instagram["images"]["https://cdn.example/two-0.jpg"] = b"<html>expired</html>"
    with pytest.raises(downloader.DownloadError, match="Picture 2"):
        downloader.download_reel_audio(URL)
    assert list(tmp_path.iterdir()) == []


# --- extraction ------------------------------------------------------------------

@pytest.fixture
def slides(tmp_path):
    paths = [tmp_path / "slide_01", tmp_path / "slide_02"]
    for path in paths:
        path.write_bytes(JPEG)
    return [str(p) for p in paths]


def _reply(**extra):
    return json.dumps({"title": "T", "summary": "S", "tools": [
        {"name": "ruflo", "functionality": "F", "problem_solved": "P", "tags": ["agents"]}],
        "image_text": ["Top tools", "ruflo.dev"], **extra})


def test_images_and_caption_reach_claude(monkeypatch, slides):
    monkeypatch.setattr(extractor.settings, "anthropic_api_key", "test")
    seen = []
    monkeypatch.setattr(extractor, "_call_claude", lambda content, **kw: (seen.append((content, kw)), _reply())[1])
    knowledge, text = extractor.extract_picture_knowledge(slides, "Try ruflo")
    content, options = seen[0]
    images = [block for block in content if block["type"] == "image"]
    assert [i["source"]["media_type"] for i in images] == ["image/jpeg"] * 2
    assert base64.b64decode(images[0]["source"]["data"]) == JPEG
    assert "Try ruflo" in content[-1]["text"] and "image_text" in options["system"]
    assert knowledge.tools[0].name == "ruflo"
    assert text == "Slide 1:\nTop tools\n\nSlide 2:\nruflo.dev"


def test_bad_reply_is_retried_once_then_fails(monkeypatch, slides):
    monkeypatch.setattr(extractor.settings, "anthropic_api_key", "test")
    replies = iter(["not json", _reply()])
    monkeypatch.setattr(extractor, "_call_claude", lambda *a, **kw: next(replies))
    assert extractor.extract_picture_knowledge(slides)[0].title == "T"

    monkeypatch.setattr(extractor, "_call_claude", lambda *a, **kw: _reply(image_text=None))
    with pytest.raises(extractor.ExtractionError):
        extractor.extract_picture_knowledge(slides)


def test_reply_in_a_markdown_fence_is_accepted(monkeypatch, slides):
    monkeypatch.setattr(extractor.settings, "anthropic_api_key", "test")
    monkeypatch.setattr(extractor, "_call_claude", lambda *a, **kw: f"```json\n{_reply()}\n```")
    assert extractor.extract_picture_knowledge(slides)[0].tools[0].name == "ruflo"


def _named(name):
    return json.dumps({"title": name, "summary": "s", "image_text": ["Meet Foo-6.3 Star"],
                       "tools": [{"name": name, "functionality": "f", "problem_solved": "p", "tags": []}]})


@pytest.mark.parametrize("kind", ["reel", "pictures"])
@pytest.mark.parametrize("first, calls", [("Foo-4o Star", 2), ("Foo 6.3 Star", 1), ("Foo", 1)])
def test_version_not_in_the_post_is_sent_back_once(monkeypatch, slides, kind, first, calls):
    seen = []

    def claude(prompt, **kw):
        seen.append(prompt)
        return _named(first if len(seen) == 1 else "Foo-6.3 Star")

    monkeypatch.setattr(extractor.settings, "anthropic_api_key", "test")
    monkeypatch.setattr(extractor, "_call_claude", claude)
    if kind == "reel":
        knowledge = extractor.extract_knowledge("", caption="Foo-6.3 Star is out")
    else:
        knowledge = extractor.extract_picture_knowledge(slides, "Foo-6.3 Star is out")[0]
    assert len(seen) == calls
    assert knowledge.tools[0].name == ("Foo-6.3 Star" if calls == 2 else first)
    assert ("Foo-4o Star" in str(seen[-1])) == (calls == 2)


# --- whole worker step -------------------------------------------------------------

def test_carousel_is_saved_to_the_library(instagram, monkeypatch, tmp_path):
    instagram["public"] = _post(_photo("one"), _photo("two"))
    db = FakeSupabase()
    db.tables["videos"] = [{"id": "v", "status": "queued", "attempt_count": 0}]
    monkeypatch.setattr(processing, "get_supabase", lambda: db)
    monkeypatch.setattr("services.deduplicator.get_supabase", lambda: db)
    monkeypatch.setattr(extractor.settings, "anthropic_api_key", "test")
    monkeypatch.setattr(extractor, "_call_claude", lambda *a, **kw: _reply())
    monkeypatch.setattr(processing, "transcribe_audio_file", lambda *a: pytest.fail("Pictures have no audio"))

    assert "error" not in processing.process_reel("v", URL)

    video = db.tables["videos"][0]
    assert video["status"] == "completed" and video["caption"] == "Try ruflo"
    assert video["video_created_at"] == "2026-01-02" and "ruflo.dev" in video["transcript"]
    assert db.tables["knowledge_items"][0]["source_type"] == "instagram_post"
    assert db.tables["tools"][0]["name"] == "ruflo"
    assert list(tmp_path.iterdir()) == []
