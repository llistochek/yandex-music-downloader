import datetime as dt
import hashlib
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum, auto
from pathlib import Path
from typing import assert_never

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
)
from mutagen.id3._specs import ID3TimeStamp, PictureType
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from strenum import LowercaseStrEnum
from yandex_music import (
    Album,
    ClientAsync,
    Track,
    YandexMusicModel,
)
from yandex_music.exceptions import NetworkError

from ymd import api, text_utils
from ymd.api import (
    ApiTrackQuality,
    Container,
    TrackDownloadInfo,
    get_download_info,
)
from ymd.mime_utils import MimeType, guess_mime_type

UNSAFE_PATH_CLEAR_RE = re.compile(r"[/\\]+")
SAFE_PATH_CLEAR_RE = re.compile(r"([^\w\-\'() ]|^\s+|[.\s]+$)")

DEFAULT_PATH_PATTERN = Path("#album-artist", "#album", "#number - #title")
DEFAULT_COVER_RESOLUTION = 400

MIN_COMPATIBILITY_LEVEL = 0
MAX_COMPATIBILITY_LEVEL = 1

AUDIO_FILE_SUFFIXES = {".mp3", ".flac", ".m4a"}
TEMPORARY_FILE_NAME_TEMPLATE = ".yandex-music-downloader.{}.tmp"
MAX_FILE_NAME_BYTE_LENGTH_WITHOUT_SUFFIX = 255 - max(
    len(suffix) for suffix in AUDIO_FILE_SUFFIXES
)


class TrackQuality(IntEnum):
    LOW = 0
    NORMAL = auto()
    LOSSLESS = auto()


class LyricsFormat(LowercaseStrEnum):
    NONE = auto()
    TEXT = auto()
    LRC = auto()


CONTAINER_MUTAGEN_MAPPING: dict[Container, type[mutagen.FileType]] = {
    Container.MP3: MP3,
    Container.FLAC: FLAC,
    Container.MP4: MP4,
}


@dataclass
class DownloadableTrack:
    download_info: TrackDownloadInfo
    path: Path
    track: Track


@dataclass
class AlbumCover:
    data: bytes
    mime_type: MimeType


@dataclass(slots=True, frozen=True)
class DownloadConfig:
    quality: ApiTrackQuality
    download_dir: Path
    path_pattern: Path
    unsafe_path: bool
    skip_existing: bool
    delay: int
    covers_cache: dict[int, AlbumCover]
    lyrics_format: LyricsFormat = LyricsFormat.NONE
    embed_cover: bool = False
    cover_resolution: int = DEFAULT_COVER_RESOLUTION
    compatibility_level: int = 1
    start_offset: int = 0


@dataclass
class RetryConfig:
    timeout: int
    max_try_count: int
    retry_delay: int

    def validate(self) -> None:
        messages = []
        if self.timeout <= 0:
            messages.append("Timeout should be more than 0")
        if self.max_try_count < 0:
            messages.append("Timeout should be positive")
        if self.retry_delay < 0:
            messages.append("Retray delay should be positive")

        if messages:
            raise RuntimeError(", ".join(messages))


@dataclass
class TrackMeta:
    track_title: str
    album_title: str
    track_artists: list[str]
    album_artists: list[str]
    track_url: str
    track_number: int | None
    disc_number: int | None
    genre: str | None
    iso8601_release_date: str | None
    release_year: str | None
    lyrics: str | None
    album_cover: AlbumCover | None


async def init_client(token: str, retry_config: RetryConfig) -> ClientAsync:
    retry_config.validate()

    client = ClientAsync(token)
    client.request.set_timeout(retry_config.timeout)

    client.request._request_wrapper = _add_retry(
        client.request._request_wrapper, retry_config
    )
    return await client.init()


def _add_retry[**ParamsP, ReturnT](
    func: Callable[ParamsP, ReturnT],
    retry_config: RetryConfig,
) -> Callable[ParamsP, ReturnT]:
    def retry_wrapper(*args, **kwargs):
        try_count = 0
        while True:
            try:
                return func(*args, **kwargs)
            except NetworkError:
                if (
                    retry_config.max_try_count == 0
                    or try_count < retry_config.max_try_count
                ):
                    try_count += 1
                    time.sleep(retry_config.retry_delay)
                    continue
                raise

    return retry_wrapper


def full_title(obj: YandexMusicModel) -> str:
    result = obj["title"]
    if result is None:
        return ""
    if version := obj["version"]:
        result += f" ({version})"
    return result


def prepare_base_path(
    path_pattern: Path,
    track: Track,
    *,
    unsafe_path: bool = False,
) -> Path:
    path_str = str(path_pattern)
    album = None
    album_artist = None
    track_artist = None
    track_position = None
    if albums := track.albums:
        album = albums[0]
        track_position = album.track_position
        if artists := album.artists:
            album_artist = artists[0]
    if artists := track.artists:
        track_artist = artists[0]
    is_multi_disc = False
    if (
        album
        and (album_volumes := getattr(album, "volumes", None))
        and len(album_volumes) > 1
    ) or (track_position and track_position.volume and track_position.volume > 1):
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
            len(album_volumes)
            if (album_volumes := getattr(album, "volumes", None))
            else track_position.volume
        )
        disc_pad_len = max(2, len(str(disc_count)))
        disc_number_padded_val = str(track_position.volume).zfill(disc_pad_len)

    if track_position and track_position.index is not None:
        index_str = str(track_position.index)
        max_track_count = (
            max(len(v) for v in album_volumes)
            if (album_volumes := getattr(album, "volumes", None))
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

    repl_dict: dict[str, str | int | None] = {
        "#number-padded": number_padded_val,
        "#number": number_val,
        "#disc-number-padded": disc_number_padded_val,
        "#disc-number": disc_number_val,
        "#album-artist": album_artist.name if album_artist else None,
        "#track-artist": track_artist.name if track_artist else None,
        "#artist-id": track_artist.id if track_artist else None,
        "#album-id": album.id if album else None,
        "#track-id": track.id,
        "#title": full_title(track),
        "#album": full_title(album) if album else None,
        "#year": album.year if album else None,
    }
    for placeholder, replacement in repl_dict.items():
        clear_re = SAFE_PATH_CLEAR_RE if not unsafe_path else UNSAFE_PATH_CLEAR_RE
        replacement_sub = clear_re.sub("_", str(replacement))
        path_str = path_str.replace(placeholder, replacement_sub)
    path = Path(path_str)

    trimmed_parts = [
        text_utils.remove_characters_to_satisfy_byte_length(
            part,
            sys.getfilesystemencoding(),
            MAX_FILE_NAME_BYTE_LENGTH_WITHOUT_SUFFIX,
        )
        for part in path.parts
    ]
    return Path(*trimmed_parts)


def set_tags(
    path: Path,
    track: Track,
    container: Container,
    lyrics: str | None,
    album_cover: AlbumCover | None,
    compatibility_level: int,
) -> None:
    file_type = CONTAINER_MUTAGEN_MAPPING.get(container)
    if file_type is None:
        msg = f"Unknown container: {container}"
        raise ValueError(msg)

    tag = file_type(path)
    album = track.albums[0] if track.albums else Album()
    genre = None
    if album.genre:
        genre = album.genre
    track_number = None
    disc_number = None
    if position := album.track_position:
        track_number = position.index
        disc_number = position.volume
    iso8601_release_date = None
    release_year: str | None = None
    if album.release_date is not None:
        iso8601_release_date = dt.datetime.fromisoformat(album.release_date).astimezone(
            dt.UTC,
        )
        release_year = str(iso8601_release_date.year)
        iso8601_release_date = iso8601_release_date.strftime("%Y-%m-%d %H:%M:%S")
    if year := album.year:
        release_year = str(year)

    track_meta = TrackMeta(
        track_title=full_title(track),
        album_title=full_title(album),
        track_artists=[artist.name for artist in track.artists if artist.name],
        album_artists=[artist.name for artist in album.artists if artist.name],
        track_number=track_number,
        disc_number=disc_number,
        genre=genre,
        iso8601_release_date=iso8601_release_date,
        release_year=release_year,
        lyrics=lyrics,
        album_cover=album_cover,
        track_url=f"https://music.yandex.ru/album/{album.id}/track/{track.id}",
    )

    if isinstance(tag, MP3):
        _set_mp3_tags(tag, track_meta)
    elif isinstance(tag, MP4):
        _set_mp4_tags(tag, track_meta, compatibility_level=compatibility_level)
    elif isinstance(tag, FLAC):
        _set_flac_tags(tag, track_meta)
    else:
        msg = "Unknown file format"
        raise RuntimeError(msg)  # noqa: TRY004

    tag.save()


def _set_mp3_tags(tag: MP3, track_meta: TrackMeta) -> None:
    tag["TIT2"] = TIT2(encoding=3, text=track_meta.track_title)
    tag["TALB"] = TALB(encoding=3, text=track_meta.album_title)
    tag["TPE1"] = TPE1(encoding=3, text=track_meta.track_artists)
    tag["TPE2"] = TPE2(encoding=3, text=track_meta.album_artists)

    if tdrc_text := track_meta.iso8601_release_date or track_meta.release_year:
        tag["TDRC"] = TDRC(encoding=3, text=[ID3TimeStamp(tdrc_text)])
    if track_meta.track_number:
        tag["TRCK"] = TRCK(encoding=3, text=str(track_meta.track_number))
    if track_meta.disc_number:
        tag["TPOS"] = TPOS(encoding=3, text=str(track_meta.disc_number))
    if track_meta.genre:
        tag["TCON"] = TCON(encoding=3, text=track_meta.genre)

    if track_meta.lyrics:
        tag["USLT"] = USLT(encoding=3, text=track_meta.lyrics)
    if track_meta.album_cover:
        tag["APIC"] = APIC(
            encoding=3,
            mime=track_meta.album_cover.mime_type.value,
            type=3,
            data=track_meta.album_cover.data,
        )

    tag["WOAF"] = WOAF(encoding=3, text=track_meta.track_url)


def _set_mp4_tags(tag: MP4, track_meta: TrackMeta, *, compatibility_level: int) -> None:
    tag["\xa9nam"] = track_meta.track_title
    tag["\xa9alb"] = track_meta.album_title
    artists_value = track_meta.track_artists
    album_artists_value = track_meta.album_artists
    if compatibility_level == 1:
        artists_value = "; ".join(track_meta.track_artists)
        album_artists_value = "; ".join(track_meta.album_artists)
    tag["\xa9ART"] = artists_value
    tag["aART"] = album_artists_value

    if track_meta.iso8601_release_date is not None:
        tag["\xa9day"] = track_meta.iso8601_release_date
    elif track_meta.release_year is not None:
        tag["\xa9day"] = track_meta.release_year
    if track_meta.track_number:
        tag["trkn"] = [(track_meta.track_number, 0)]
    if track_meta.disc_number:
        tag["disk"] = [(track_meta.disc_number, 0)]
    if track_meta.genre:
        tag["\xa9gen"] = track_meta.genre

    if track_meta.lyrics:
        tag["\xa9lyr"] = track_meta.lyrics
    if track_meta.album_cover:
        mime_mp4_dict = {
            MimeType.JPEG: MP4Cover.FORMAT_JPEG,
            MimeType.PNG: MP4Cover.FORMAT_PNG,
        }
        mp4_image_format = mime_mp4_dict.get(track_meta.album_cover.mime_type)
        if mp4_image_format is None:
            msg = "Unsupported cover type"
            raise RuntimeError(msg)
        tag["covr"] = [
            MP4Cover(track_meta.album_cover.data, imageformat=mp4_image_format)
        ]
    tag["\xa9cmt"] = track_meta.track_url


def _set_flac_tags(tag: FLAC, track_meta: TrackMeta) -> None:
    tag["title"] = track_meta.track_title
    tag["album"] = track_meta.album_title
    tag["artist"] = track_meta.track_artists
    tag["albumartist"] = track_meta.album_artists

    if date_text := track_meta.iso8601_release_date or track_meta.release_year:
        tag["date"] = date_text
    if track_meta.track_number:
        tag["tracknumber"] = str(track_meta.track_number)
    if track_meta.disc_number:
        tag["discnumber"] = str(track_meta.disc_number)
    if track_meta.genre:
        tag["genre"] = track_meta.genre

    if track_meta.lyrics:
        tag["lyrics"] = track_meta.lyrics
    if track_meta.album_cover is not None:
        pic = Picture()
        pic.type = PictureType.COVER_FRONT
        pic.data = track_meta.album_cover.data
        pic.mime = track_meta.album_cover.mime_type.value
        tag.add_picture(pic)
    tag["comment"] = track_meta.track_url


async def download_track(
    track_info: DownloadableTrack, download_config: DownloadConfig
) -> None:
    target_path = track_info.path
    track = track_info.track
    client = track.client

    if not isinstance(client, ClientAsync):
        msg = "Incorrect client in track"
        raise TypeError(msg)

    text_lyrics = None
    if download_config.lyrics_format != LyricsFormat.NONE and (
        lyrics_info := track.lyrics_info
    ):
        if (
            download_config.lyrics_format == LyricsFormat.LRC
            and lyrics_info.has_available_sync_lyrics
        ):
            lrc_path = target_path.with_suffix(".lrc")
            if not lrc_path.is_file() and (
                track_lyrics := track.get_lyrics(format_="LRC")
            ):
                lyrics = track_lyrics.fetch_lyrics()
                write_via_temporary_file(lyrics.encode("utf-8"), lrc_path)
        elif lyrics_info.has_available_text_lyrics and (
            track_lyrics := track.get_lyrics(format_="TEXT")
        ):
            text_lyrics = track_lyrics.fetch_lyrics()

    embeded_cover: AlbumCover | None = None
    if track.cover_uri is not None:
        album_cover = await _download_track_cover(
            track, download_config.cover_resolution, download_config.covers_cache
        )
        if download_config.embed_cover:
            embeded_cover = album_cover
        else:
            mime_suffix_dict = {MimeType.JPEG: ".jpg", MimeType.PNG: ".png"}
            file_suffix = mime_suffix_dict.get(album_cover.mime_type)
            if file_suffix is None:
                msg = "Unknown mime type"
                raise RuntimeError(msg)
            cover_path = target_path.parent / ("cover" + file_suffix)
            if not cover_path.is_file():
                write_via_temporary_file(album_cover.data, cover_path)

    download_info = track_info.download_info
    track_data = await api.get_track(download_info, client)

    write_via_temporary_file(
        track_data,
        target_path,
        temporary_file_hook=lambda tmp_path: set_tags(
            path=tmp_path,
            track=track,
            container=download_info.file_format.container,
            lyrics=text_lyrics,
            album_cover=embeded_cover,
            compatibility_level=download_config.compatibility_level,
        ),
    )


async def _download_track_cover(
    track: Track, cover_resolution: int, covers_cache: dict[int, AlbumCover]
) -> AlbumCover:
    cached_album_cover: AlbumCover | None = None
    album_id: int | None = None
    if track.albums:
        album_id = track.albums[0].id
        cached_album_cover = covers_cache.get(album_id)

    if cached_album_cover is not None:
        return cached_album_cover

    cover_size = (
        "orig" if cover_resolution == -1 else f"{cover_resolution}x{cover_resolution}"
    )
    cover_bytes = await track.download_cover_bytes_async(size=cover_size)
    mime_type = guess_mime_type(cover_bytes)
    if mime_type is None:
        msg = "Unknown cover mime type"
        raise RuntimeError(msg)

    album_cover = AlbumCover(data=cover_bytes, mime_type=mime_type)

    if album_id is not None:
        covers_cache[album_id] = album_cover

    return album_cover


async def to_downloadable_track(
    track: Track,
    quality: ApiTrackQuality,
    base_path: Path,
) -> DownloadableTrack:
    api_quality = ApiTrackQuality.NORMAL
    if quality == ApiTrackQuality.LOW:
        api_quality = ApiTrackQuality.LOW
    elif quality == ApiTrackQuality.NORMAL:
        api_quality = ApiTrackQuality.NORMAL
    elif quality == ApiTrackQuality.LOSSLESS:
        api_quality = ApiTrackQuality.LOSSLESS

    if not isinstance(track.client, ClientAsync):
        msg = "Incorrect client in track"
        raise TypeError(msg)

    download_info = await get_download_info(
        track=track, track_quality=api_quality, client=track.client
    )
    container = download_info.file_format.container

    match container:
        case Container.MP3:
            suffix = ".mp3"
        case Container.MP4:
            suffix = ".m4a"
        case Container.FLAC:
            suffix = ".flac"
        case _:
            assert_never(container)

    target_path = str(base_path) + suffix
    return DownloadableTrack(
        download_info=download_info,
        track=track,
        path=Path(target_path),
    )


def write_via_temporary_file(
    data: bytes,
    target_path: Path,
    temporary_file_hook: Callable[[Path], None] | None = None,
) -> Path:
    target_name = hashlib.sha256(target_path.name.encode()).hexdigest()
    temporary_file = target_path.parent / (
        TEMPORARY_FILE_NAME_TEMPLATE.format(target_name)
    )
    try:
        temporary_file.write_bytes(data)
        if temporary_file_hook is not None:
            temporary_file_hook(temporary_file)
    except InterruptedError:
        temporary_file.unlink()
        raise
    temporary_file.rename(target_path)
    return target_path
