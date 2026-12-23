import base64
import hashlib
import hmac
import random
import time
from collections.abc import AsyncGenerator, AsyncIterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import assert_never

from Crypto.Cipher import AES
from yandex_music import ClientAsync, Playlist, Track
from yandex_music.exceptions import NetworkError, UnauthorizedError
from yandex_music.utils.sign_request import DEFAULT_SIGN_KEY

from ymd import mime_utils
from ymd.file import AlbumCover, Codec, Container, FileFormat
from ymd.log import logger

_CODEC_TO_FILE_FORMAT = {
    "flac": FileFormat(Container.FLAC, Codec.FLAC),
    "flac-mp4": FileFormat(Container.MP4, Codec.FLAC),
    "mp3": FileFormat(Container.MP3, Codec.MP3),
    "aac": FileFormat(Container.MP4, Codec.AAC),
    "he-aac": FileFormat(Container.MP4, Codec.AAC),
    "aac-mp4": FileFormat(Container.MP4, Codec.AAC),
    "he-aac-mp4": FileFormat(Container.MP4, Codec.AAC),
}


@dataclass(slots=True, frozen=True)
class TrackDownloadInfo:
    quality: str
    file_format: FileFormat
    urls: list[str]
    decryption_key: str
    bitrate: int

    @property
    def any_download_url(self) -> str:
        return random.choice(self.urls)


DEFAULT_TIMEOUT_SECONDS = 15
FETCH_PAGE_SIZE = 32


class TrackQuality(StrEnum):
    lq = "compact"
    nq = "optimal"
    lossless = "perfect"


@dataclass
class DownloadableTrack:
    download_info: TrackDownloadInfo
    path: Path
    track: Track


async def to_downloadable_track(
    track: Track,
    quality: TrackQuality,
    base_path: Path,
) -> DownloadableTrack:

    if not isinstance(track.client, ClientAsync):
        msg = "Incorrect client in track"
        raise TypeError(msg)

    download_info = await get_download_info(
        track=track,
        track_quality=quality,
        client=track.client,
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


async def album_tracks_gen(
    album_id: int | str,
    client: ClientAsync,
) -> AsyncGenerator[Track]:
    full_album = await client.albums_with_tracks(album_id)
    if full_album and (volumes := full_album.volumes):
        for volume in volumes:
            for track in volume:
                if track.albums:
                    track.albums[0].volumes = volumes
                yield track


async def albums_tracks_gen(
    albums_ids: AsyncIterable[int | str],
    client: ClientAsync,
) -> AsyncGenerator[Track]:
    async for album_id in albums_ids:
        async for track in album_tracks_gen(album_id, client):
            yield track


async def playlist_tracks_gen(
    playlist: Playlist,
    client: ClientAsync,
    start_offset: int = 0,
) -> AsyncGenerator[Track]:
    tracks = await playlist.fetch_tracks_async()
    for i in range(start_offset, len(tracks), FETCH_PAGE_SIZE):
        page_ids = [t.id for t in tracks[i : i + FETCH_PAGE_SIZE]]
        for track in await client.tracks(page_ids):
            yield track


async def get_download_info(
    track: Track,
    track_quality: TrackQuality,
    client: ClientAsync,
) -> TrackDownloadInfo:
    current_timestamp = int(time.time())
    get_file_info_params = {
        "ts": current_timestamp,
        "trackId": track.id,
        "quality": track_quality.name,
        "codecs": ",".join(_CODEC_TO_FILE_FORMAT.keys()),
        "transports": "encraw",
    }

    params_values = [str(e) for e in get_file_info_params.values()]
    hmac_sign = hmac.new(
        key=DEFAULT_SIGN_KEY.encode(),
        msg="".join(params_values).replace(",", "").encode(),
        digestmod=hashlib.sha256,
    )
    sign = base64.b64encode(hmac_sign.digest()).decode()[:-1]
    get_file_info_params["sign"] = sign

    try:
        resp: dict = await client.request.get(
            "https://api.music.yandex.net/get-file-info",
            params=get_file_info_params,
        )  # ty: ignore[invalid-assignment]
    except NetworkError, UnauthorizedError:
        logger.warning(
            "Невозможно загрузить трек",
            track=track.title,
            artists=get_artists(track),
        )
        raise

    download_info = resp["downloadInfo"]
    raw_codec = download_info["codec"]
    file_format = _CODEC_TO_FILE_FORMAT.get(raw_codec)
    if file_format is None:
        msg = f"Unknown codec: {raw_codec}"
        raise ValueError(msg)
    return TrackDownloadInfo(
        quality=download_info["quality"],
        file_format=file_format,
        urls=download_info["urls"],
        bitrate=download_info["bitrate"],
        decryption_key=download_info.get("key"),
    )


async def get_track(download_info: TrackDownloadInfo, client: ClientAsync) -> bytes:
    data = await client.request.retrieve(download_info.any_download_url)
    if download_info.decryption_key:
        data = decrypt_data(data, download_info.decryption_key)
    return data


def decrypt_data(data: bytes, key: str) -> bytes:
    aes = AES.new(
        key=bytes.fromhex(key),
        nonce=bytes(12),
        mode=AES.MODE_CTR,
    )

    return aes.decrypt(data)


def get_artists(track: Track) -> str:
    return ", ".join(artist["name"] for artist in track.artists)


async def download_track_cover(
    track: Track,
    cover_resolution: int,
    covers_cache: dict[int, AlbumCover],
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
    mime_type = mime_utils.guess_mime_type(cover_bytes)
    if mime_type is None:
        msg = "Unknown cover mime type"
        raise RuntimeError(msg)

    album_cover = AlbumCover(data=cover_bytes, mime_type=mime_type)

    if album_id is not None:
        covers_cache[album_id] = album_cover

    return album_cover
