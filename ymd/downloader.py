import asyncio
from asyncio import Queue
from collections.abc import AsyncIterable
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path

import backoff
from yandex_music import ClientAsync, Track
from yandex_music.exceptions import NetworkError

from ymd import api, file
from ymd.api import (
    DownloadableTrack,
    TrackQuality,
    get_artists,
)
from ymd.file import AlbumCover, CompatibilityLevel
from ymd.log import logger
from ymd.mime_utils import MimeType

_STOP_WORKER = object()

ORIGINAL_COVER_RESOLUTION = -1
DEFAULT_MAX_RETRIES = 10
DEFAULT_MAX_CONCURRENCY = 5


class LyricsFormat(StrEnum):
    NONE = auto()
    TEXT = auto()
    LRC = auto()


@dataclass(slots=True, frozen=True)
class DownloadConfig:
    quality: TrackQuality
    download_dir: Path
    path_pattern: Path
    unsafe_path: bool
    skip_existing: bool
    lyrics_format: LyricsFormat = LyricsFormat.NONE
    embed_cover: bool = False
    cover_resolution: int = ORIGINAL_COVER_RESOLUTION
    compatibility_level: CompatibilityLevel = CompatibilityLevel.M4A
    start_offset: int = 0
    max_retries: int = DEFAULT_MAX_RETRIES
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY


class TrackDownloader:
    def __init__(self, download_config: DownloadConfig) -> None:
        self._download_config = download_config
        self._download_conuter = self._download_config.start_offset
        self._total_tracks = 0
        self._track_queue = Queue()
        self._all_tracks_in_queue = False
        self._covers_cache: dict[int, AlbumCover] = {}

        self._download_and_save_track = backoff.on_exception(
            backoff.expo,
            NetworkError,
            max_tries=self._download_config.max_retries,
        )(self._download_and_save_track)

    async def download_tracks(self, tracks: AsyncIterable[Track]) -> None:
        workers = [
            asyncio.create_task(self._start_download_worker(), name=f"worker-{i}")
            for i in range(self._download_config.max_concurrency)
        ]

        async for track in tracks:
            self._total_tracks += 1
            await self._track_queue.put(track)

        self._all_tracks_in_queue = True

        for _ in range(self._download_config.max_concurrency):
            await self._track_queue.put(_STOP_WORKER)

        await self._track_queue.join()

        for worker in workers:
            worker.cancel()

    async def _start_download_worker(self) -> None:
        while True:
            track = await self._track_queue.get()

            if track is _STOP_WORKER:
                self._track_queue.task_done()
                break

            try:
                await self._download_and_save_track(track)
            except NetworkError:
                logger.error(
                    "Ошибка загрузки",
                    done=self._download_conuter,
                    total=self._total_tracks
                    if self._all_tracks_in_queue
                    else "неизвестно",
                    track=track.title,
                    artists=get_artists(track),
                )
            finally:
                self._track_queue.task_done()

    async def _download_and_save_track(self, track: Track) -> None:
        if not track.available:
            self._download_conuter += 1
            logger.warning(
                "Трек не доступен для скачивания",
                done=self._download_conuter,
                total=self._total_tracks if self._all_tracks_in_queue else "неизвестно",
                track=track.title,
                artists=get_artists(track),
            )
            return

        save_path = self._download_config.download_dir / file.prepare_base_path(
            path_pattern=self._download_config.path_pattern,
            track=track,
            unsafe_path=self._download_config.unsafe_path,
        )

        if self._download_config.skip_existing and any(
            save_path.with_suffix(suffix).is_file()
            for suffix in file.AUDIO_FILE_SUFFIXES
        ):
            self._download_conuter += 1
            logger.debug(
                "Трек уже скачан",
                done=self._download_conuter,
                total=self._total_tracks if self._all_tracks_in_queue else "неизвестно",
                track=track.title,
                artists=get_artists(track),
            )
            return

        save_dir = save_path.parent
        if not save_dir.is_dir():
            save_dir.mkdir(parents=True)

        downloadable = await api.to_downloadable_track(
            track, self._download_config.quality, save_path
        )
        bitrate = downloadable.download_info.bitrate
        format_info = "[" + downloadable.download_info.file_format.codec.name
        if bitrate > 0:
            format_info += f" {bitrate}kbps"
        format_info += "]"

        await self._download_track(track_info=downloadable)

        self._download_conuter += 1
        logger.info(
            "Загружен трек",
            done=self._download_conuter,
            total=self._total_tracks if self._all_tracks_in_queue else "неизвестно",
            track=track.title,
            artists=get_artists(track),
        )

    @property
    def _status(self) -> str:
        return (
            f"{self._download_conuter}/{self._total_tracks}"
            if self._all_tracks_in_queue
            else f"{self._download_conuter}/..."
        )

    async def _download_track(self, track_info: DownloadableTrack) -> None:
        track = track_info.track
        target_path = track_info.path
        client = track.client

        if not isinstance(client, ClientAsync):
            msg = "Incorrect client in track"
            raise TypeError(msg)

        text_lyrics = None
        if self._download_config.lyrics_format != LyricsFormat.NONE and (
            lyrics_info := track.lyrics_info
        ):
            if (
                self._download_config.lyrics_format == LyricsFormat.LRC
                and lyrics_info.has_available_sync_lyrics
            ):
                lrc_path = target_path.with_suffix(".lrc")
                if not lrc_path.is_file() and (
                    track_lyrics := track.get_lyrics(format_="LRC")
                ):
                    lyrics = track_lyrics.fetch_lyrics()
                    file.write_via_temporary_file(lyrics.encode("utf-8"), lrc_path)
            elif lyrics_info.has_available_text_lyrics and (
                track_lyrics := track.get_lyrics(format_="TEXT")
            ):
                text_lyrics = track_lyrics.fetch_lyrics()

        embedded_cover: AlbumCover | None = None
        if track.cover_uri is not None:
            album_cover = await api.download_track_cover(
                track,
                self._download_config.cover_resolution,
                self._covers_cache,
            )
            if self._download_config.embed_cover:
                embedded_cover = album_cover
            else:
                mime_suffix_dict = {MimeType.JPEG: ".jpg", MimeType.PNG: ".png"}
                file_suffix = mime_suffix_dict.get(album_cover.mime_type)
                if file_suffix is None:
                    msg = "Unknown mime type"
                    raise RuntimeError(msg)
                cover_path = target_path.parent / ("cover" + file_suffix)
                if not cover_path.is_file():
                    file.write_via_temporary_file(album_cover.data, cover_path)

        download_info = track_info.download_info
        track_data = await api.get_track(download_info, client)

        file.write_via_temporary_file(
            data=track_data,
            target_path=target_path,
            temporary_file_hook=lambda tmp_path: file.set_tags(
                path=tmp_path,
                track=track,
                container=download_info.file_format.container,
                lyrics=text_lyrics,
                album_cover=embedded_cover,
                compatibility_level=self._download_config.compatibility_level,
            ),
        )
