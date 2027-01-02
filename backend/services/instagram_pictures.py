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


def _is_video(slide: dict) -> bool:
    return bool(slide.get("video_versions") or slide.get("video_dash_manifest"))


def _image_url(slide: dict) -> str | None:
    """The full picture (for a video slide, its cover frame).

    Instagram lists the uncropped original first, then smaller sizes, then square crops
    that can cut off text. Logged-out responses leave the widths empty.
    """
    candidates = [c for c in (slide.get("image_versions2") or {}).get("candidates") or [] if c.get("url")]
    for candidate in candidates:
        if (candidate.get("width") or 0) <= MAX_PICTURE_WIDTH:
            return candidate["url"]
    return candidates[0]["url"] if candidates else slide.get("display_uri")


def picture_post_from_media(media: dict) -> PicturePost | None:
    """None when every slide is a video with something to listen to: those keep the audio pipeline."""
    slides = media.get("carousel_media") or [media]
    has_sound = any(slide.get("has_audio") is not False for slide in slides)
    if all(_is_video(slide) for slide in slides) and has_sound:
        return None
    urls = [url for url in map(_image_url, slides) if url]
    if not urls:
        return None
    caption = ((media.get("caption") or {}).get("text") or "").strip() or None
    taken = media.get("taken_at")
    post_date = dt.datetime.fromtimestamp(int(taken), dt.timezone.utc).date() if taken else None
    return PicturePost(urls[:MAX_PICTURES], caption, post_date)


class InstagramIE(_YtDlpInstagramIE):
    """Raises PicturePost instead of yt-dlp's "There is no video in this post".

    The class name matters: yt-dlp derives the extractor key from it, so registering
    this class replaces the built-in Instagram extractor. Both the logged-in and the
    public route hand the post to `_extract_product`.
    """

    def _extract_product(self, product_info, *args, **kwargs):
        media = product_info[0] if isinstance(product_info, list) and product_info else product_info
        post = picture_post_from_media(media) if isinstance(media, dict) else None
        if post:
            raise post
        return super()._extract_product(product_info, *args, **kwargs)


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
