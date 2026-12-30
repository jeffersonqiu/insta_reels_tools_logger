"""Picture posts (single photo and carousel): detection and image download.

yt-dlp only handles video, but it already fetches the full post metadata. The
extractor subclass below reads that metadata, so no extra Instagram request is made.
"""

import datetime as dt
import os

from yt_dlp.extractor.instagram import InstagramIE as _YtDlpInstagramIE
from yt_dlp.networking import Request

MAX_PICTURES = 20  # Instagram's own carousel limit
MAX_PICTURE_BYTES = 5 * 1024 * 1024  # Claude's per-image limit
MAX_PICTURE_WIDTH = 1600  # Claude downsizes beyond this, so larger files only cost bandwidth


class PicturePost(Exception):
    """The link is a post with pictures. `image_paths` is filled once they are downloaded."""

    def __init__(self, image_urls: list[str], caption: str | None, post_date: dt.date | None):
        super().__init__("Instagram picture post")
        self.image_urls = image_urls
        self.caption = caption
        self.post_date = post_date
        self.image_paths: list[str] = []


def _slides(media: dict) -> list[dict]:
    """The post's slides; a single photo or video is one slide. Handles both Instagram API shapes."""
    if media.get("carousel_media"):
        return media["carousel_media"]
    edges = (media.get("edge_sidecar_to_children") or {}).get("edges") or []
    return [edge["node"] for edge in edges if edge.get("node")] or [media]


def _is_video(slide: dict) -> bool:
    return bool(slide.get("video_versions") or slide.get("video_dash_manifest")
                or slide.get("video_url") or slide.get("is_video"))


def _image_url(slide: dict) -> str | None:
    """Largest rendition up to MAX_PICTURE_WIDTH (for a video slide, its cover frame)."""
    candidates = [(c.get("width") or 0, c["url"])
                  for c in (slide.get("image_versions2") or {}).get("candidates") or [] if c.get("url")]
    candidates += [(c.get("config_width") or 0, c["src"]) for c in slide.get("display_resources") or [] if c.get("src")]
    if not candidates:
        return slide.get("display_url")
    fitting = [c for c in candidates if c[0] <= MAX_PICTURE_WIDTH]
    return max(fitting)[1] if fitting else min(candidates)[1]


def _caption(media: dict) -> str | None:
    caption = media.get("caption")
    text = caption.get("text") if isinstance(caption, dict) else caption
    if not text:
        edges = (media.get("edge_media_to_caption") or {}).get("edges") or []
        text = edges[0]["node"].get("text") if edges else None
    return (text or "").strip() or None


def picture_post_from_media(media: dict) -> PicturePost | None:
    """None when every slide is a video: those keep the audio pipeline."""
    slides = _slides(media)
    if all(_is_video(slide) for slide in slides):
        return None
    urls = [url for url in map(_image_url, slides) if url]
    if not urls:
        return None
    taken = media.get("taken_at") or media.get("taken_at_timestamp")
    post_date = dt.datetime.fromtimestamp(int(taken), dt.timezone.utc).date() if taken else None
    return PicturePost(urls[:MAX_PICTURES], _caption(media), post_date)


class InstagramIE(_YtDlpInstagramIE):
    """Raises PicturePost instead of yt-dlp's "There is no video in this post".

    The class name matters: yt-dlp derives the extractor key from it, so registering
    this class replaces the built-in Instagram extractor.
    """

    def _check(self, media) -> None:
        post = picture_post_from_media(media) if isinstance(media, dict) and media else None
        if post:
            raise post

    def _extract_product(self, product_info):  # logged-in API and embed page
        self._check(product_info[0] if isinstance(product_info, list) and product_info else product_info)
        return super()._extract_product(product_info)

    def _download_json(self, *args, **kwargs):  # public GraphQL
        result = super()._download_json(*args, **kwargs)
        data = result.get("data") if isinstance(result, dict) else None
        if isinstance(data, dict):
            self._check(data.get("xdt_shortcode_media"))
        return result


def picture_media_type(content: bytes) -> str | None:
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def download_pictures(ydl, post: PicturePost, directory: str) -> None:
    """Save every slide in order. Any failure fails the post, so a retry gets the whole carousel."""
    for number, url in enumerate(post.image_urls, start=1):
        with ydl.urlopen(Request(url, headers={"Referer": "https://www.instagram.com/"})) as response:
            content = response.read(MAX_PICTURE_BYTES + 1)
        if len(content) > MAX_PICTURE_BYTES or not picture_media_type(content):
            raise ValueError(f"Picture {number} is too large or not a supported image.")
        path = os.path.join(directory, f"slide_{number:02d}")
        with open(path, "wb") as stream:
            stream.write(content)
        post.image_paths.append(path)
