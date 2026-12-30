"""Photo and carousel posts, driven through the real yt-dlp machinery with canned Instagram responses."""

import base64
import datetime as dt
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import downloader, extractor, processing
from services.instagram_pictures import InstagramIE, PicturePost, picture_post_from_media
from test_knowledge_items import FakeSupabase

URL = "https://www.instagram.com/reel/DAbCdEfGhIj/"
JPEG = b"\xff\xd8\xff\xe0fake-jpeg-"
COOKIES = ("# Netscape HTTP Cookie File\n"
           ".instagram.com\tTRUE\t/\tTRUE\t4102444800\tsessionid\tPRIVATE_VALUE\n")


def _candidates(name, *widths):
    return {"candidates": [{"url": f"https://cdn.example/{name}-{w}.jpg", "width": w, "height": w} for w in widths]}


def _api_photo(name="photo"):
    return {"media_type": 1, "image_versions2": _candidates(name, 2160, 1080, 640)}


def _api_video(name="clip"):
    return {"media_type": 2, "image_versions2": _candidates(name, 1080),
            "video_versions": [{"url": f"https://cdn.example/{name}.mp4", "width": 720, "height": 1280}]}


def _api_media(**extra):
    return {"pk": "3500000000000000000", "taken_at": 1767312000, "caption": {"text": " Try ruflo "},
            "user": {"username": "someone", "pk": "1"}, **extra}


def _graphql_node(name, video=False):
    return {"display_url": f"https://cdn.example/{name}.jpg", "is_video": video, "shortcode": name,
            **({"video_url": f"https://cdn.example/{name}.mp4"} if video else {})}


def _graphql_media(*children, **extra):
    media = {"taken_at_timestamp": 1767312000, "owner": {"username": "someone"},
             "edge_media_to_caption": {"edges": [{"node": {"text": "Try ruflo"}}]}, **extra}
    if children:
        media["edge_sidecar_to_children"] = {"edges": [{"node": c} for c in children]}
    return media


# --- detection ---------------------------------------------------------------

@pytest.mark.parametrize("media, expected", [
    (_api_media(**_api_photo()), ["photo-1080"]),
    (_api_media(carousel_media=[_api_photo("one"), _api_photo("two")]), ["one-1080", "two-1080"]),
    (_api_media(carousel_media=[_api_video("clip"), _api_photo("two")]), ["clip-1080", "two-1080"]),
    (_graphql_media(**_graphql_node("solo")), ["solo"]),
    (_graphql_media(_graphql_node("one"), _graphql_node("two")), ["one", "two"]),
])
def test_pictures_found_in_slide_order(media, expected):
    post = picture_post_from_media(media)
    assert post.image_urls == [f"https://cdn.example/{name}.jpg" for name in expected]
    assert post.caption == "Try ruflo" and post.post_date == dt.date(2026, 1, 2)


@pytest.mark.parametrize("media", [
    _api_media(**_api_video()),
    _api_media(carousel_media=[_api_video("a"), _api_video("b")]),
    _graphql_media(**_graphql_node("solo", video=True)),
    _graphql_media(_graphql_node("a", video=True)),
    _api_media(),
])
def test_video_only_posts_stay_on_the_audio_pipeline(media):
    assert picture_post_from_media(media) is None


# --- download through real yt-dlp ----------------------------------------------

@pytest.fixture
def instagram(monkeypatch, tmp_path):
    """Serve canned Instagram JSON and CDN bytes; nothing reaches the network."""
    monkeypatch.setattr(downloader.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(downloader.settings, "instagram_cookies_b64", "")
    state = {"api": None, "graphql": None, "images": {}, "requested": []}

    def fake_json(self, url, video_id, *args, **kwargs):
        if "/info/" in url:
            return {"items": [state["api"]]} if state["api"] else {}
        if "graphql" in url:
            return {"data": {"xdt_shortcode_media": state["graphql"]}}
        return {"status": "ok"}

    def fake_urlopen(self, request):
        state["requested"].append(request.url)
        return io.BytesIO(state["images"].get(request.url, JPEG + request.url.encode()))

    monkeypatch.setattr(InstagramIE.__mro__[1], "_download_json", fake_json)
    monkeypatch.setattr(downloader.YoutubeDL, "urlopen", fake_urlopen)
    return state


@pytest.mark.parametrize("logged_in", [True, False])
@pytest.mark.parametrize("carousel", [True, False])
def test_picture_post_is_downloaded(instagram, monkeypatch, tmp_path, logged_in, carousel):
    if logged_in:
        monkeypatch.setattr(downloader.settings, "instagram_cookies_b64", base64.b64encode(COOKIES.encode()).decode())
        instagram["api"] = _api_media(
            **({"carousel_media": [_api_photo("one"), _api_photo("two")]} if carousel else _api_photo("one")))
    else:
        nodes = [_graphql_node("one"), _graphql_node("two")]
        instagram["graphql"] = _graphql_media(*nodes) if carousel else _graphql_media(**nodes[0])

    with pytest.raises(PicturePost) as caught:
        downloader.download_reel_audio(URL)

    post = caught.value
    assert post.caption == "Try ruflo" and post.post_date == dt.date(2026, 1, 2)
    assert len(post.image_paths) == len(instagram["requested"]) == (2 if carousel else 1)
    for path, url in zip(post.image_paths, instagram["requested"]):
        assert Path(path).read_bytes() == JPEG + url.encode()
    downloader.cleanup_reel_audio(post.image_paths[0])
    assert list(tmp_path.iterdir()) == []


def test_non_image_response_fails_the_post_and_leaves_nothing(instagram, tmp_path):
    instagram["graphql"] = _graphql_media(_graphql_node("one"), _graphql_node("two"))
    instagram["images"]["https://cdn.example/two.jpg"] = b"<html>expired</html>"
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


# --- whole worker step -------------------------------------------------------------

def test_carousel_is_saved_to_the_library(instagram, monkeypatch, tmp_path):
    instagram["graphql"] = _graphql_media(_graphql_node("one"), _graphql_node("two"))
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
