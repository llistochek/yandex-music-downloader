import datetime as dt
import hashlib
import os
import re
import sys
import time
import typing
import logging
import unicodedata
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from enum import IntEnum, auto
from pathlib import Path
from typing import Optional, Union

import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.id3._frames import (
    APIC,
    TALB,
    TCON,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TRCK,
    USLT,
    WOAF,
    TCOM,
    TEXT,
)
from mutagen.id3._specs import ID3TimeStamp, PictureType
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from mutagen.mp4 import MP4FreeForm
from strenum import LowercaseStrEnum
from yandex_music import (
    Album,
    Client,
    Track,
    YandexMusicModel,
)
from yandex_music.exceptions import NetworkError

from ymd import api, text_utils
from ymd.api import (
    ApiTrackQuality,
    Container,
    CustomDownloadInfo,
    get_download_info,
)
from ymd.mime_utils import MimeType, guess_mime_type

UNSAFE_PATH_CLEAR_RE = re.compile(r"[/\\]+")
SAFE_PATH_CLEAR_RE = re.compile(r"([^\w\-\'() ]|^\s+|[.\s]+$)")

DEFAULT_PATH_PATTERN = Path("#album-artist", "#album", "#number - #title")
DEFAULT_COVER_RESOLUTION = 400

# Optional credits must not inherit unlimited network retries.
MAX_CREDIT_RETRIES = 2
_fetching_credits = ContextVar("fetching_credits", default=False)

MIN_COMPATIBILITY_LEVEL = 0
MAX_COMPATIBILITY_LEVEL = 1

AUDIO_FILE_SUFFIXES = {".mp3", ".flac", ".m4a"}
TEMPORARY_FILE_NAME_TEMPLATE = ".yandex-music-downloader.{}.tmp"
MAX_FILE_NAME_BYTE_LENGTH_WITHOUT_SUFFIX = 255 - max(
    len(suffix) for suffix in AUDIO_FILE_SUFFIXES
)


class CoreTrackQuality(IntEnum):
    LOW = 0
    NORMAL = auto()
    LOSSLESS = auto()


class LyricsFormat(LowercaseStrEnum):
    NONE = auto()
    TEXT = auto()
    LRC = auto()


CONTAINER_MUTAGEN_MAPPING: dict[Container, type[mutagen.FileType]] = {  # type: ignore
    Container.MP3: MP3,
    Container.FLAC: FLAC,
    Container.MP4: MP4,
}


@dataclass
class DownloadableTrack:
    download_info: CustomDownloadInfo
    path: Path
    track: Track
    credits: Optional[dict[str, str]] = None


@dataclass
class AlbumCover:
    data: bytes
    mime_type: MimeType


def init_client(
    token: str, timeout: int, max_try_count: int, retry_delay: int
) -> Client:
    assert timeout > 0
    assert max_try_count >= 0
    assert retry_delay >= 0

    client = Client(token)
    client.request.set_timeout(timeout)

    original_wrapper = client.request._request_wrapper

    def retry_wrapper(*args, **kwargs):
        try_count = 0
        retry_limit = max_try_count
        if _fetching_credits.get():
            retry_limit = min(max_try_count or MAX_CREDIT_RETRIES, MAX_CREDIT_RETRIES)
        while True:
            try:
                return original_wrapper(*args, **kwargs)
            except NetworkError as error:
                if retry_limit == 0 or try_count < retry_limit:
                    try_count += 1
                    time.sleep(retry_delay)
                    continue
                raise error

    client.request._request_wrapper = retry_wrapper
    return client.init()


def full_title(obj: YandexMusicModel) -> str:
    result = obj["title"]
    if result is None:
        return ""
    if version := obj["version"]:
        result += f" ({version})"
    return result



def normalize_dashes(value: str) -> str:
    """Use a short hyphen without surrounding whitespace in metadata."""
    return re.sub(r"\s*[-‐‑‒–—―−]\s*", "-", value)


def normalize_title(value: str) -> str:
    """Normalize titles without discarding intentional Cyrillic casing."""
    value = normalize_dashes(value)
    if not any(char.isalpha() and "CYRILLIC" in unicodedata.name(char, "") for char in value):
        return value.title()
    if not any(char.islower() for char in value):
        value = value.lower()
    for index, char in enumerate(value):
        if char.isalpha():
            return value[:index] + char.upper() + value[index + 1:]
    return value


def normalized_full_title(obj: YandexMusicModel) -> str:
    # Normalize title and version separately, before composing the full title.
    result = obj["title"]
    if result is None:
        return ""
    result = normalize_title(result)
    if version := obj["version"]:
        result += f" ({normalize_title(version)})"
    return result


def prepare_base_path(
    path_pattern: Path, track: Track, unsafe_path: bool = False,
    credits: Optional[dict[str, str]] = None,
    normalize_titles: bool = False,
) -> Path:
    path_str = str(path_pattern)
    album = None
    album_artist_names = None
    track_artist_names = None
    amp_track_artists = []
    track_artist = None
    track_position = None
    if albums := track.albums:
        album = albums[0]
        track_position = album.track_position
        if artists := album.artists:
            album_artist_names = ", ".join(a.name for a in artists if a.name) or None
    if artists := track.artists:
        track_artist = artists[0]
        amp_track_artists = [a.name for a in artists if a.name]
        track_artist_names = ", ".join(amp_track_artists) or None
    is_multi_disc = False
    if album and getattr(album, "volumes", None) and len(album.volumes) > 1:
        is_multi_disc = True
    elif track_position and track_position.volume and track_position.volume > 1:
        is_multi_disc = True

    has_disc_placeholder = (
        "#disc-number" in path_str or "#disc-number-padded" in path_str
    )

    disc_number_val = None
    disc_number_padded_val = None
    number_val = None
    number_padded_val = None

    if track_position and track_position.volume is not None:
        disc_number_val = str(track_position.volume)
        disc_count = (
            len(album.volumes)
            if album and getattr(album, "volumes", None)
            else track_position.volume
        )
        disc_pad_len = max(2, len(str(disc_count)))
        disc_number_padded_val = str(track_position.volume).zfill(disc_pad_len)

    if track_position and track_position.index is not None:
        index_str = str(track_position.index)
        max_track_count = (
            max(len(v) for v in album.volumes)
            if album and getattr(album, "volumes", None)
            else (album.track_count if album and album.track_count else None)
        )
        pad_length = len(str(max_track_count)) if max_track_count else 2
        padded_index_str = index_str.zfill(pad_length)

        if is_multi_disc and not has_disc_placeholder and track_position.volume:
            number_val = f"{track_position.volume}.{index_str}"
            number_padded_val = f"{track_position.volume}.{padded_index_str}"
        else:
            number_val = index_str
            number_padded_val = padded_index_str

    repl_dict: dict[str, Union[str, int, None]] = {
        "#number-padded": number_padded_val,
        "#number": number_val,
        "#disc-number-padded": disc_number_padded_val,
        "#disc-number": disc_number_val,
        "#album-artist": album_artist_names,
        "#track-artist": track_artist_names,
        "#artist-id": track_artist.id if track_artist else None,
        "#album-id": album.id if album else None,
        "#track-id": track.id,
        "#title": normalized_full_title(track) if normalize_titles else full_title(track),
        "#album": (normalized_full_title(album) if normalize_titles else full_title(album)) if album else None,
        "#year": album.year if album else None,
    }
    credits = credits or {}
    credit_replacements = {
        "#composer": credits.get("composer", ""),
        "#writer": credits.get("composer", ""),
        "#lyricist": credits.get("lyricist", ""),
    }
    if normalize_titles:
        for key in ("#album-artist", "#track-artist"):
            value = repl_dict[key]
            if isinstance(value, str):
                repl_dict[key] = normalize_dashes(value.title())
        credit_replacements = {key: value.title() for key, value in credit_replacements.items()}
    clear_re = UNSAFE_PATH_CLEAR_RE if unsafe_path else SAFE_PATH_CLEAR_RE
    # Clean individual names before joining so the requested separator survives.
    cleaned_track_artists = [
        clear_re.sub("_", normalize_dashes(name.title()) if normalize_titles else name)
        for name in amp_track_artists
    ]
    artist_replacements = {
        "#track-artist-amp": " & ".join(cleaned_track_artists) or "None",
        "#track-artist-semicolon": ";".join(cleaned_track_artists) or "None",
    }
    # Credits arrive as comma-separated strings, unlike the artist objects.
    for placeholder, value in credit_replacements.items():
        names = [clear_re.sub("_", name.strip()) for name in value.split(",") if name.strip()]
        artist_replacements[placeholder + "-amp"] = " & ".join(names)
        artist_replacements[placeholder + "-semicolon"] = ";".join(names)
    # Prepare replacement values once. Match longer placeholders first so
    # variants such as #track-artist-amp are not consumed by #track-artist.
    replacements = {
        key: clear_re.sub("_", str(value)) for key, value in repl_dict.items()
    }
    replacements.update({
        key: clear_re.sub("_", value) for key, value in credit_replacements.items()
    })
    replacements.update(artist_replacements)
    placeholder_re = re.compile("|".join(
        re.escape(key) for key in sorted(replacements, key=len, reverse=True)
    ))

    # Render each original path component before Path can discard empty ones.
    # Keep the fallback local to the path; never change the credits dictionary.
    # Preserve drive-relative paths (for example C:folder on Windows).
    drive_prefix = path_pattern.drive if not path_pattern.root else ""
    rendered_components = []
    for component in path_str[len(drive_prefix):].split(os.sep):
        missing_credit = False

        def replace_placeholder(match: re.Match) -> str:
            nonlocal missing_credit
            placeholder = match.group(0)
            replacement = replacements[placeholder]
            if not replacement.strip() and placeholder.startswith(
                ("#composer", "#writer", "#lyricist")
            ):
                missing_credit = True
            return replacement

        # re.sub scans the original component, not the returned metadata.
        rendered = placeholder_re.sub(replace_placeholder, component)
        if missing_credit and rendered.strip() in ("", ".", ".."):
            rendered = "Автор не заполнен"
        rendered_components.append(rendered)
    path_str = drive_prefix + os.sep.join(rendered_components)
    path = Path(path_str)

    # Windows limits filename components in UTF-16 code units, not UTF-8 bytes.
    # UTF-16-LE has no BOM and uses two bytes per code unit.
    filename_encoding = "utf-16-le" if sys.platform == "win32" else sys.getfilesystemencoding()
    filename_byte_limit = MAX_FILE_NAME_BYTE_LENGTH_WITHOUT_SUFFIX * (2 if sys.platform == "win32" else 1)
    trimmed_parts = [
        text_utils.remove_characters_to_satisfy_byte_length(
            part, filename_encoding, filename_byte_limit
        )
        for part in path.parts
    ]
    return Path(*trimmed_parts)

def fetch_track_credits(
    client: Client,
    track_id: Union[int, str],
) -> dict[str, str]:
    result: dict[str, str] = {}

    role_mapping = {
        "автор музыки": "composer",
        "автор текста": "lyricist",
        "composer": "composer",
        "lyricist": "lyricist",
    }

    try:
        context_token = _fetching_credits.set(True)
        try:
            response = client.tracks_credits(track_id)
        finally:
            _fetching_credits.reset(context_token)

        if not response or not response.credits:
            return result

        for credit in response.credits:
            if not credit.title or not credit.value:
                continue

            role = role_mapping.get(
                credit.title.strip().casefold()
            )

            if role is None:
                continue

            value = credit.value.strip()

            if not value:
                continue

            if role in result:
                if result[role] != value:
                    result[role] += ", " + value
            else:
                result[role] = value

    except Exception as error:
        logging.getLogger("yandex-music-downloader").error(
            "Не удалось получить авторов трека %s: %s",
            track_id,
            error,
        )
        return {}

    return result

def set_tags(
    path: Path,
    track: Track,
    container: Container,
    lyrics: Optional[str],
    album_cover: Optional[AlbumCover],
    compatibility_level: int,
    credits: Optional[dict[str, str]] = None,
    normalize_titles: bool = False,
) -> None:
    file_type = CONTAINER_MUTAGEN_MAPPING.get(container)
    if file_type is None:
        raise ValueError(f"Unknown container: {container}")

    tag = file_type(path)
    album = track.albums[0] if track.albums else Album()
    album_title = full_title(album)
    track_title = full_title(track)
    track_artists = [a.name for a in track.artists if a.name]
    album_artists = [a.name for a in album.artists if a.name]
    genre = None
    if album.genre:
        genre = album.genre
    if normalize_titles:
        album_title = normalized_full_title(album)
        track_title = normalized_full_title(track)
        track_artists = [normalize_dashes(name.title()) for name in track_artists]
        album_artists = [normalize_dashes(name.title()) for name in album_artists]
        if genre:
            genre = genre.title()
    track_number = None
    disc_number = None
    if position := album.track_position:
        track_number = position.index
        disc_number = position.volume
    iso8601_release_date = None
    release_year: Optional[str] = None
    if album.release_date is not None:
        iso8601_release_date = dt.datetime.fromisoformat(album.release_date).astimezone(
            dt.timezone.utc
        )
        release_year = str(iso8601_release_date.year)
        iso8601_release_date = iso8601_release_date.strftime("%Y-%m-%d %H:%M:%S")
    if year := album.year:
        release_year = str(year)
    track_url = f"https://music.yandex.ru/album/{album.id}/track/{track.id}"

    if isinstance(tag, MP3):
        tag["TIT2"] = TIT2(encoding=3, text=track_title)
        tag["TALB"] = TALB(encoding=3, text=album_title)
        tag["TPE1"] = TPE1(encoding=3, text=track_artists)
        tag["TPE2"] = TPE2(encoding=3, text=album_artists)

        if tdrc_text := iso8601_release_date or release_year:
            tag["TDRC"] = TDRC(encoding=3, text=[ID3TimeStamp(tdrc_text)])
        if track_number:
            tag["TRCK"] = TRCK(encoding=3, text=str(track_number))
        if disc_number:
            tag["TPOS"] = TPOS(encoding=3, text=str(disc_number))
        if genre:
            tag["TCON"] = TCON(encoding=3, text=genre)

        if lyrics:
            tag["USLT"] = USLT(encoding=3, text=lyrics)
        if album_cover:
            tag["APIC"] = APIC(
                encoding=3,
                mime=album_cover.mime_type.value,
                type=3,
                data=album_cover.data,
            )

        tag["WOAF"] = WOAF(
            encoding=3,
            text=track_url,
        )
    elif isinstance(tag, MP4):
        tag["\xa9nam"] = track_title
        tag["\xa9alb"] = album_title
        artists_value = track_artists
        album_artists_value = album_artists
        if compatibility_level == 1:
            artists_value = "; ".join(track_artists)
            album_artists_value = "; ".join(album_artists)
        tag["\xa9ART"] = artists_value
        tag["aART"] = album_artists_value

        if iso8601_release_date is not None:
            tag["\xa9day"] = iso8601_release_date
        elif release_year is not None:
            tag["\xa9day"] = release_year
        if track_number:
            tag["trkn"] = [(track_number, 0)]
        if disc_number:
            tag["disk"] = [(disc_number, 0)]
        if genre:
            tag["\xa9gen"] = genre

        if lyrics:
            tag["\xa9lyr"] = lyrics
        if album_cover:
            mime_mp4_dict = {
                MimeType.JPEG: MP4Cover.FORMAT_JPEG,
                MimeType.PNG: MP4Cover.FORMAT_PNG,
            }
            mp4_image_format = mime_mp4_dict.get(album_cover.mime_type)
            if mp4_image_format is None:
                raise RuntimeError("Unsupported cover type")
            tag["covr"] = [MP4Cover(album_cover.data, imageformat=mp4_image_format)]
        tag["\xa9cmt"] = track_url
    elif isinstance(tag, FLAC):
        tag["title"] = track_title
        tag["album"] = album_title
        tag["artist"] = track_artists
        tag["albumartist"] = album_artists

        if date_text := iso8601_release_date or release_year:
            tag["date"] = date_text
        if track_number:
            tag["tracknumber"] = str(track_number)
        if disc_number:
            tag["discnumber"] = str(disc_number)
        if genre:
            tag["genre"] = genre

        if lyrics:
            tag["lyrics"] = lyrics
        if album_cover is not None:
            pic = Picture()
            pic.type = PictureType.COVER_FRONT
            pic.data = album_cover.data
            pic.mime = album_cover.mime_type.value
            tag.add_picture(pic)
        tag["comment"] = track_url
    else:
        raise RuntimeError("Unknown file format")


    # Optional composition credits
    if credits:
        composer = credits.get("composer")
        lyricist = credits.get("lyricist")
        if normalize_titles:
            composer = composer.title() if composer else composer
            lyricist = lyricist.title() if lyricist else lyricist

        if isinstance(tag, MP3):
            if composer:
                tag["TCOM"] = TCOM(
                    encoding=3,
                    text=composer,
                )

            if lyricist:
                tag["TEXT"] = TEXT(
                    encoding=3,
                    text=lyricist,
                )

        elif isinstance(tag, MP4):
            if composer:
                tag["\xa9wrt"] = composer

            if lyricist:
                tag["----:com.apple.iTunes:LYRICIST"] = [
                    MP4FreeForm(lyricist.encode("utf-8"))
                ]

        elif isinstance(tag, FLAC):
            if composer:
                tag["composer"] = composer

            if lyricist:
                tag["lyricist"] = lyricist

    tag.save()



def download_track(
    track_info: DownloadableTrack,
    cover_resolution: int = DEFAULT_COVER_RESOLUTION,
    lyrics_format: LyricsFormat = LyricsFormat.NONE,
    embed_cover: bool = False,
    covers_cache: Optional[dict[int, AlbumCover]] = None,
    compatibility_level: int = 1,
    add_credits: bool = False,
    normalize_titles: bool = False,
):
    if embed_cover and covers_cache is None:
        raise RuntimeError("covers_cache isn't provided")
    covers_cache = typing.cast(dict[int, AlbumCover], covers_cache)
    target_path = track_info.path
    track = track_info.track
    client = typing.cast(Client, track.client)
    assert client

    text_lyrics = None
    if lyrics_format != LyricsFormat.NONE and (lyrics_info := track.lyrics_info):
        if lyrics_format == LyricsFormat.LRC and lyrics_info.has_available_sync_lyrics:
            lrc_path = target_path.with_suffix(".lrc")
            if not lrc_path.is_file() and (
                track_lyrics := track.get_lyrics(format_="LRC")
            ):
                lyrics = track_lyrics.fetch_lyrics()
                write_via_temporary_file(lyrics.encode("utf-8"), lrc_path)
        elif lyrics_info.has_available_text_lyrics:
            if track_lyrics := track.get_lyrics(format_="TEXT"):
                text_lyrics = track_lyrics.fetch_lyrics()

    cover = None
    if track.cover_uri is not None:
        if cover_resolution == -1:
            cover_size = "orig"
        else:
            cover_size = f"{cover_resolution}x{cover_resolution}"
        cover_bytes = track.download_cover_bytes(size=cover_size)
        mime_type = guess_mime_type(cover_bytes)
        if mime_type is None:
            raise RuntimeError("Unknown cover mime type")
        album_cover = AlbumCover(data=cover_bytes, mime_type=mime_type)
        if embed_cover:
            album = track.albums[0] if track.albums else Album()
            if album.id and (cached_cover := covers_cache.get(album.id)):
                cover = cached_cover
            else:
                if album.id:
                    cover = covers_cache[album.id] = album_cover
        else:
            mime_suffix_dict = {MimeType.JPEG: ".jpg", MimeType.PNG: ".png"}
            file_suffix = mime_suffix_dict.get(album_cover.mime_type)
            if file_suffix is None:
                raise RuntimeError("Unknown mime type")
            cover_path = target_path.parent / ("cover" + file_suffix)
            if not cover_path.is_file():
                write_via_temporary_file(album_cover.data, cover_path)

    download_info = track_info.download_info
    track_data = api.download_track(client, download_info)

    credits = None

    if add_credits:
        credits = track_info.credits
        if credits is None:
            # Keep direct callers of download_track() backward compatible.
            credits = fetch_track_credits(client, track.id)

    write_via_temporary_file(
        track_data,
        target_path,
        temporary_file_hook=lambda tmp_path: set_tags(
            tmp_path,
            track,
            download_info.file_format.container,
            text_lyrics,
            cover,
            compatibility_level,
            credits=credits,
            **({"normalize_titles": True} if normalize_titles else {}),
        ),
    )

def to_downloadable_track(
    track: Track, quality: CoreTrackQuality, base_path: Path
) -> DownloadableTrack:
    api_quality = ApiTrackQuality.NORMAL
    if quality == CoreTrackQuality.LOW:
        api_quality = ApiTrackQuality.LOW
    elif quality == CoreTrackQuality.NORMAL:
        api_quality = ApiTrackQuality.NORMAL
    elif quality == CoreTrackQuality.LOSSLESS:
        api_quality = ApiTrackQuality.LOSSLESS

    download_info = get_download_info(track, api_quality)
    container = download_info.file_format.container

    if container == Container.MP3:
        suffix = ".mp3"
    elif container == Container.MP4:
        suffix = ".m4a"
    elif container == Container.FLAC:
        suffix = ".flac"
    else:
        raise RuntimeError("Unknown codec")

    target_path = str(base_path) + suffix
    return DownloadableTrack(
        download_info=download_info,
        track=track,
        path=Path(target_path),
    )


class FileSaveError(OSError):
    """A filesystem error while saving a downloaded file."""


def write_via_temporary_file(
    data: bytes,
    target_path: Path,
    temporary_file_hook: Optional[Callable[[Path], None]] = None,
) -> Path:
    target_name = hashlib.sha256(target_path.name.encode()).hexdigest()
    temporary_file = target_path.parent / (
        TEMPORARY_FILE_NAME_TEMPLATE.format(target_name)
    )
    try:
        temporary_file.write_bytes(data)
        if temporary_file_hook is not None:
            temporary_file_hook(temporary_file)
        # Unlike rename(), replace() also overwrites existing files on Windows.
        temporary_file.replace(target_path)
    except BaseException as error:
        # Clean up on write, tagging, replacement or interruption failures.
        # Do not let a cleanup error hide the original failure.
        try:
            temporary_file.unlink(missing_ok=True)
        except OSError as cleanup_error:
            logging.getLogger("yandex-music-downloader").error(
                "Не удалось удалить временный файл %s: %s",
                temporary_file,
                cleanup_error,
            )
        if isinstance(error, OSError) and not isinstance(error, InterruptedError):
            raise FileSaveError(
                f"Не удалось сохранить файл {target_path}: {error}"
            ) from error
        raise
    return target_path
