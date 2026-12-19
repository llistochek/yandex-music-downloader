import argparse
import logging
import re
import warnings
from argparse import ArgumentTypeError
from asyncio import Semaphore, TaskGroup
from collections.abc import AsyncGenerator, AsyncIterable, Callable
from pathlib import Path
from urllib.parse import urlparse

from yandex_music import Album, ClientAsync, Playlist, Track

from ymd import core
from ymd.core import DownloadConfig, RetryConfig

DEFAULT_DELAY = 0

TRACK_RE = re.compile(r"track/(\d+)")
ALBUM_RE = re.compile(r"album/(\d+)$")
ARTIST_RE = re.compile(r"artist/(\d+)$")
PLAYLIST_RE = re.compile(r"playlists/(.+)$")

FETCH_PAGE_SIZE = 32
MAX_WORKERS = 4

logger = logging.getLogger("yandex-music-downloader")


def checked_int_arg(
    min_value: int, max_value: int | None = None
) -> Callable[[str], int]:
    def func(astr: str) -> int:
        aint = int(astr)
        if aint >= min_value and (max_value is None or aint <= max_value):
            return aint
        error_text = f"Значение должен быть >= {min_value}"
        if max_value is not None:
            error_text += f" и <= {max_value}"
        raise ArgumentTypeError(error_text)

    return func


def cover_resolution_arg(astr: str) -> int:
    if astr == "original":
        return -1
    return checked_int_arg(100)(astr)


def lyrics_format_arg(astr: str) -> core.LyricsFormat:
    try:
        return core.LyricsFormat(astr)
    except ValueError as err:
        msg = f"Допустимые значения: {','.join(core.LyricsFormat)}"
        raise ArgumentTypeError(msg) from err


def get_artists(track: Track) -> str:
    return ", ".join(artist["name"] for artist in track.artists)


async def main() -> int:
    parser = create_argparser()
    args = parser.parse_args()

    logging.basicConfig(
        format="%(asctime)s |%(levelname)s| %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        level=logging.DEBUG if args.debug else logging.ERROR,
    )

    if not validate_url_and_set_element_id(args):
        print("Параметер url указан в неверном формате")
        return 1

    client = await core.init_client(
        token=args.token,
        retry_config=RetryConfig(
            timeout=args.timeout,
            max_try_count=args.tries,
            retry_delay=args.retry_delay,
        ),
    )

    if args.artist_id is not None:
        result_tracks = await get_tracks_of_artist(
            artist_id=args.artist_id,
            client=client,
            only_music=args.only_music,
            stick_to_artist=args.stick_to_artist,
        )

    elif args.album_id is not None:
        result_tracks = album_tracks_gen(args.album_id, client)

    elif args.track_id is not None:

        async def _single_track() -> AsyncIterable[Track]:
            tracks = await client.tracks(args.track_id)
            yield tracks.pop()

        result_tracks = _single_track()
    elif args.playlist_id is not None:
        playlist = await client.playlist(args.playlist_id)
        if playlist is None:
            msg = f"Playlist {args.playlist_id} not found"
            raise RuntimeError(msg)

        result_tracks = playlist_tracks_gen(playlist, client, args.start_offset)
    else:
        msg = "Invalid ID argument"
        raise ValueError(msg)

    download_config = DownloadConfig(
        quality=args.quality,
        lyrics_format=args.lyrics_format,
        embed_cover=args.embed_cover,
        cover_resolution=args.cover_resolution,
        covers_cache={},
        compatibility_level=args.compatibility_level,
        download_dir=args.dir,
        path_pattern=args.path_pattern,
        unsafe_path=args.unsafe_path,
        skip_existing=args.skip_existing,
        delay=args.delay,
        start_offset=args.start_offset,
    )

    downloader = TrackDownloader(download_config)

    await downloader.download_tracks(tracks=result_tracks)

    return 0


async def get_tracks_of_artist(
    artist_id: str,
    client: ClientAsync,
    *,
    only_music: bool,
    stick_to_artist: bool,
) -> AsyncGenerator[Track]:

    album_filter = create_artist_album_filter(
        artist_id=artist_id, only_music=only_music, stick_to_artist=stick_to_artist
    )

    async def albums_id_gen() -> AsyncGenerator[int]:
        has_next = True
        page = 0

        while has_next:
            albums_info = await client.artists_direct_albums(artist_id, page)

            if albums_info is None:
                msg = f"У артиста {artist_id} не найдены альбомы"
                warnings.warn(msg, stacklevel=2)
                break

            for album in filter(album_filter, albums_info.albums):
                if album.id is None:
                    msg = f"У альбома {album} нет id"
                    warnings.warn(msg, stacklevel=2, category=RuntimeWarning)
                    continue

                yield album.id

            pager = albums_info.pager

            if pager is None:
                break

            page = pager.page + 1
            has_next = pager.per_page * page < pager.total

    return albums_tracks_gen(albums_id_gen(), client)


def create_artist_album_filter(
    artist_id: str, *, only_music: bool, stick_to_artist: bool
) -> Callable[[Album], bool]:
    def album_filter(album: Album) -> bool:
        title = album.title
        if album.id is None or not album.available:
            print(f'Альбом "{title}" не доступен для скачивания')
        elif only_music and album.meta_type != "music":
            print(f'Альбом "{title}" пропущен т.к. не является музыкальным')
        elif stick_to_artist and album.artists[0].id != int(artist_id):
            print(f'Альбом "{title}" пропущен из-за флага --stick-to-artist')
        else:
            return True
        return False

    return album_filter


class TrackDownloader:
    def __init__(self, download_config: DownloadConfig):
        self._download_config = download_config
        self._semaphore = Semaphore(FETCH_PAGE_SIZE)
        self._download_conuter = self._download_config.start_offset
        self._total_track_count = 0

        if not download_config.download_dir.is_dir():
            download_config.download_dir.mkdir(parents=True, exist_ok=True)

    async def download_tracks(self, tracks: AsyncIterable[Track]):
        async with TaskGroup() as tg:
            async for track in tracks:
                tg.create_task(self._download_with_semaphore(track=track))
                self._total_track_count += 1
            print(f"Загрузка треков: {self._total_track_count}")

    async def _download_with_semaphore(self, track: Track):
        async with self._semaphore:
            await self._download_track(track)

    async def _download_track(self, track: Track):
        self._download_conuter += 1
        progress_status = f"[{self._download_conuter}/{self._total_track_count}] "

        if not track.available:
            print(
                f'{progress_status}Трек "{get_artists(track)}" - "{track.title}" не доступен для скачивания'
            )
            return

        save_path = self._download_config.download_dir / core.prepare_base_path(
            path_pattern=self._download_config.path_pattern,
            track=track,
            unsafe_path=self._download_config.unsafe_path,
        )

        if self._download_config.skip_existing and any(
            save_path.with_suffix(suffix).is_file()
            for suffix in core.AUDIO_FILE_SUFFIXES
        ):
            print(
                f'{progress_status}Трек "{get_artists(track)}" - "{track.title}" уже скачан'
            )
            return

        save_dir = save_path.parent
        if not save_dir.is_dir():
            save_dir.mkdir(parents=True)

        downloadable = await core.to_downloadable_track(
            track, self._download_config.quality, save_path
        )
        bitrate = downloadable.download_info.bitrate
        format_info = "[" + downloadable.download_info.file_format.codec.name
        if bitrate > 0:
            format_info += f" {bitrate}kbps"
        format_info += "]"

        print(f"{progress_status}{format_info} Загружается {downloadable.path}")

        await core.download_track(
            track_info=downloadable, download_config=self._download_config
        )


def validate_url_and_set_element_id(args: argparse.Namespace) -> bool:
    """Разбирает `args.url` и проставляет соответствующий `*_id` в `args`.

    По пути URL определяет тип ресурса (артист / альбом / трек / плейлист)
    и записывает id в `args.artist_id`, `args.album_id`, `args.track_id`
    или `args.playlist_id`. Регулярки проверяются по порядку.

    Args:
        args: Namespace с полем `url` (может быть `None`).

    Returns:
        `True`, если `url is None` или URL успешно разобран;
        `False`, если URL задан, но не соответствует ни одному формату.
    """
    if args.url is None:
        return True

    parsed_url = urlparse(args.url)
    path = parsed_url.path
    if match := ARTIST_RE.search(path):
        args.artist_id = match.group(1)
    elif match := ALBUM_RE.search(path):
        args.album_id = match.group(1)
    elif match := TRACK_RE.search(path):
        args.track_id = match.group(1)
    elif match := PLAYLIST_RE.search(path):
        args.playlist_id = match.group(1)
    else:
        return False

    return True


async def album_tracks_gen(
    album_id: int | str, client: ClientAsync
) -> AsyncGenerator[Track]:
    full_album = await client.albums_with_tracks(album_id)
    if full_album and (volumes := full_album.volumes):
        for volume in volumes:
            for track in volume:
                if track.albums:
                    track.albums[0].volumes = volumes
                yield track


async def albums_tracks_gen(
    albums_ids: AsyncIterable[int | str], client: ClientAsync
) -> AsyncGenerator[Track]:
    async for album_id in albums_ids:
        async for track in album_tracks_gen(album_id, client):
            yield track


async def playlist_tracks_gen(
    playlist: Playlist, client: ClientAsync, start_offset: int = 0
) -> AsyncGenerator[Track]:
    tracks = await playlist.fetch_tracks_async()
    for i in range(start_offset, len(tracks), FETCH_PAGE_SIZE):
        page_ids = [t.id for t in tracks[i : i + FETCH_PAGE_SIZE]]
        for track in await client.tracks(page_ids):
            yield track


def create_argparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Загрузчик музыки с сервиса Яндекс.Музыка",
        formatter_class=argparse.RawTextHelpFormatter,
    )

    common_group = parser.add_argument_group("Общие параметры")
    common_group.add_argument(
        "--quality",
        metavar="<Качество>",
        default=0,
        type=checked_int_arg(0, 2),
        help=(
            "Качество трека:\n"
            "0 - Низкое (AAC 64kbps)\n"
            "1 - Оптимальное (AAC 192kbps)\n"
            "2 - Лучшее (FLAC)\n"
            "(по умолчанию: %(default)s)"
        ),
    )
    common_group.add_argument(
        "--skip-existing", action="store_true", help="Пропускать уже загруженные треки"
    )
    common_group.add_argument(
        "--lyrics-format",
        type=lyrics_format_arg,
        default=core.LyricsFormat.NONE,
        help=show_default("Формат текста песни"),
        choices=core.LyricsFormat,
    )
    common_group.add_argument(
        "--embed-cover", action="store_true", help="Встраивать обложку в аудиофайл"
    )
    common_group.add_argument(
        "--cover-resolution",
        default=core.DEFAULT_COVER_RESOLUTION,
        metavar="<Разрешение обложки>",
        type=cover_resolution_arg,
        help=show_default(
            'Разрешение обложки (в пикселях). Передайте "original" для загрузки в оригинальном (наилучшем) разрешении'
        ),
    )
    common_group.add_argument(
        "--delay",
        default=DEFAULT_DELAY,
        metavar="<Задержка>",
        type=checked_int_arg(0),
        help=show_default("Задержка между запросами, в секундах"),
    )
    common_group.add_argument(
        "--stick-to-artist",
        action="store_true",
        help="Загружать альбомы, созданные только данным исполнителем",
    )
    common_group.add_argument(
        "--only-music",
        action="store_true",
        help="Загружать только музыкальные альбомы (пропускать подкасты и аудиокниги)",
    )
    common_group.add_argument(
        "--compatibility-level",
        metavar="<Уровень совместимости>",
        default=1,
        type=checked_int_arg(
            core.MIN_COMPATIBILITY_LEVEL, core.MAX_COMPATIBILITY_LEVEL
        ),
        help=show_default(
            "Уровень совместимости, "
            f"от {core.MIN_COMPATIBILITY_LEVEL} до {core.MAX_COMPATIBILITY_LEVEL}. "
            "См. README для подробного описания"
        ),
    )

    network_group = parser.add_argument_group("Сетевые параметры")
    network_group.add_argument(
        "--timeout",
        metavar="<Время ожидания>",
        default=20,
        type=checked_int_arg(1),
        help=show_default(
            "Время ожидания ответа от сервера, в секундах. Увеличьте если возникают сетевые ошибки"
        ),
    )
    network_group.add_argument(
        "--tries",
        metavar="<Количество попыток>",
        default=20,
        type=checked_int_arg(0),
        help=show_default(
            "Количество попыток при возникновении сетевых ошибок. 0 - бесконечное количество попыток"
        ),
    )
    network_group.add_argument(
        "--retry-delay",
        metavar="<Задержка>",
        default=5,
        type=checked_int_arg(0),
        help=show_default("Задержка между повторными запросами при сетевых ошибках"),
    )
    common_group.add_argument("--debug", action="store_true", help=argparse.SUPPRESS)
    common_group.add_argument(
        "--start-offset",
        metavar="<№ трека>",
        default=0,
        type=checked_int_arg(0),
        help=show_default(
            "С какого трека начать скачивание (полезно для больших плейлистов)"
        ),
    )

    id_group_meta = parser.add_argument_group("ID")
    id_group = id_group_meta.add_mutually_exclusive_group(required=True)
    id_group.add_argument("--artist-id", metavar="<ID исполнителя>")
    id_group.add_argument("--album-id", metavar="<ID альбома>")
    id_group.add_argument("--track-id", metavar="<ID трека>")
    id_group.add_argument(
        "--playlist-id", metavar="<владелец плейлиста>/<тип плейлиста>"
    )
    id_group.add_argument("-u", "--url", help="URL исполнителя/альбома/трека/плейлиста")

    path_group = parser.add_argument_group("Указание пути")
    path_group.add_argument(
        "--unsafe-path",
        action="store_true",
        help="Не очищать путь от недопустимых символов",
    )
    path_group.add_argument(
        "--dir",
        default=".",
        metavar="<Папка>",
        help=show_default("Папка для загрузки музыки"),
        type=Path,
    )
    path_group.add_argument(
        "--path-pattern",
        default=core.DEFAULT_PATH_PATTERN,
        metavar="<Паттерн>",
        type=Path,
        help=show_default(
            "Поддерживает следующие заполнители:"
            " #number, #track-artist, #album-artist, #title,"
            " #album, #year, #artist-id, #album-id, #track-id, #number-padded,"
            " #disc-number, #disc-number-padded"
        ),
    )

    auth_group = parser.add_argument_group("Авторизация")
    auth_group.add_argument(
        "--token",
        required=True,
        metavar="<Токен>",
        help="Токен для авторизации. См. README для способов получения",
    )

    return parser


def show_default(text: str | None = None) -> str:
    default = "по умолчанию: %(default)s"
    if text is None:
        return default
    return f"{text} ({default})"
