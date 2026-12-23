import asyncio
import re
import warnings
from collections.abc import AsyncGenerator, AsyncIterable, Callable
from pathlib import Path
from typing import Any, override
from urllib.parse import urlparse

import rich_click as click
from click import Choice, Context, IntRange, Parameter, ParamType
from rich_click import UsageError
from yandex_music import Album, ClientAsync, Track
from yandex_music.utils.request_async import Request

from ymd import api
from ymd.api import (
    DEFAULT_TIMEOUT_SECONDS,
    TrackQuality,
)
from ymd.downloader import (
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_MAX_RETRIES,
    DownloadConfig,
    LyricsFormat,
    TrackDownloader,
)
from ymd.file import CompatibilityLevel
from ymd.log import logger

DEFAULT_DELAY = 0

TRACK_RE = re.compile(r"track/(\d+)")
ALBUM_RE = re.compile(r"album/(\d+)$")
ARTIST_RE = re.compile(r"artist/(\d+)$")
PLAYLIST_RE = re.compile(r"playlists/(.+)$")

DEFAULT_PATH_PATTERN = Path("#album-artist", "#album", "#number - #title")
MINIMUM_COVER_RESOLUTION = 100


class CoverResolutionType(ParamType[int, int | str]):
    name = "разрешение обложки"

    @override
    def convert(
        self,
        value: int | str,
        param: Parameter | None,
        ctx: Context | None,
    ) -> int:
        if value == "original":
            return -1
        try:
            parsed_value = int(value)
        except ValueError:
            self.fail(f"Неизвестное значение: {value}", param=param, ctx=ctx)
        if parsed_value < MINIMUM_COVER_RESOLUTION:
            self.fail("Минимальный размер обложки 100 px")
        return parsed_value


def lyrics_format_arg(astr: str) -> LyricsFormat:
    try:
        return LyricsFormat(astr)
    except ValueError as err:
        msg = f"Допустимые значения: {','.join(LyricsFormat)}"
        raise click.BadParameter(msg) from err


def get_artists(track: Track) -> str:
    return ", ".join(artist["name"] for artist in track.artists)


@click.command("ymd", context_settings={"show_default": True})
@click.option(
    "--quality",
    type=click.Choice([quality.value for quality in TrackQuality]),
    default=TrackQuality.lossless.value,
    help="Качество трека",
)
@click.option(
    "--skip-existing",
    is_flag=True,
    help="Пропускать уже загруженные треки",
)
@click.option(
    "--lyrics-format",
    type=Choice(fmt.value for fmt in LyricsFormat),
    default=LyricsFormat.NONE.value,
    help="Формат текста песни",
)
@click.option(
    "--embed-cover",
    is_flag=True,
    help="Встраивать обложку в аудио файл",
)
@click.option(
    "--cover-resolution",
    default="original",
    type=CoverResolutionType(),
    help='Разрешение обложки (в пикселях). Передайте "original" для загрузки в оригинальном (наилучшем) разрешении',
)
@click.option(
    "--stick-to-artist",
    is_flag=True,
    help="Загружать альбомы, созданные только данным исполнителем",
)
@click.option(
    "--only-music",
    is_flag=True,
    help="Загружать только музыкальные альбомы (пропускать подкасты и аудиокниги)",
)
@click.option(
    "--compatibility-level",
    metavar="УРОВЕНЬ",
    default=CompatibilityLevel.M4A.value,
    type=Choice(level.value for level in CompatibilityLevel),
    help="Уровень совместимости, см. README для подробного описания",
)
@click.option(
    "--timeout",
    metavar="ВРЕМЯ ОЖИДАНИЯ",
    default=DEFAULT_TIMEOUT_SECONDS,
    type=IntRange(min=1, max_open=True),
    help="Время ожидания ответа от сервера, в секундах. Увеличьте если возникают сетевые ошибки",
)
@click.option(
    "--retries",
    metavar="КОЛИЧЕСТВО ПОПЫТОК",
    default=DEFAULT_MAX_RETRIES,
    type=IntRange(min=0, max_open=True),
    help="Количество попыток при возникновении сетевых ошибок. 0 - бесконечное количество попыток",
)
@click.option(
    "--max-concurrency",
    metavar="ЧИСЛО",
    default=DEFAULT_MAX_CONCURRENCY,
    type=IntRange(min=1, max_open=True),
    help="Количество параллельных скачиваний",
)
@click.option("--debug", is_flag=True, hidden=True)
@click.option(
    "--start-offset",
    metavar="№ ТРЕКА",
    default=0,
    type=IntRange(min=0, max_open=True),
    help="С какого трека начать скачивание (полезно для больших плейлистов)",
)
@click.option("--artist-id", metavar="ID ИСПОЛНИТЕЛЯ")
@click.option("--album-id", metavar="ID АЛЬБОМА")
@click.option("--track-id", metavar="ID ТРЕКА")
@click.option("--playlist-id", metavar="ID ПЛЕЙЛИСТА")
@click.option("--url", metavar="URL", help="URL исполнителя/альбома/трека/плейлиста")
@click.option(
    "--unsafe-path",
    is_flag=True,
    help="Не очищать путь от недопустимых символов",
)
@click.option(
    "--dir",
    default=".",
    metavar="ПАПКА",
    help="Папка для загрузки музыки",
    type=click.Path(path_type=Path),
)
@click.option(
    "--path-pattern",
    default=DEFAULT_PATH_PATTERN,
    metavar="ПАТТЕРН",
    type=click.Path(path_type=Path),
    help=(
        "Поддерживает следующие заполнители:"
        " #number, #track-artist, #album-artist, #title,"
        " #album, #year, #artist-id, #album-id, #track-id, #number-padded,"
        " #disc-number, #disc-number-padded"
    ),
)
@click.option(
    "--token",
    required=True,
    metavar="ТОКЕН",
    help="Токен для авторизации. См. README для способов получения",
)
@click.pass_context
def main(ctx: click.Context, **kwargs: Any) -> int:  # noqa: ANN401, ARG001

    id_params = ["artist_id", "album_id", "track_id", "playlist_id", "url"]
    provided = [p for p in id_params if ctx.params[p] is not None]
    if not provided:
        msg = (
            "Необходимо указать один из параметров: "
            "--artist-id, --album-id, --track-id, --playlist-id, --url"
        )
        raise UsageError(msg)

    if len(provided) > 1:
        params = ", ".join("--" + p.replace("_", "-") for p in provided)
        msg = f"Параметры {params} взаимоисключающие, укажите только один"
        raise UsageError(msg)

    if not validate_url_and_set_element_id(ctx.params):
        msg = "Параметр url указан в неверном формате"
        raise UsageError(msg)

    return asyncio.run(_main(ctx))


async def _main(ctx: click.Context) -> int:
    params = ctx.params

    client = await ClientAsync(
        token=params["token"],
        request=Request(timeout=params["timeout"]),
    ).init()

    if params["artist_id"] is not None:
        result_tracks = await get_tracks_of_artist(
            artist_id=params["artist_id"],
            client=client,
            only_music=params["only_music"],
            stick_to_artist=params["stick_to_artist"],
        )

    elif params["album_id"] is not None:
        result_tracks = api.album_tracks_gen(params["album_id"], client)

    elif params["track_id"] is not None:

        async def single_track() -> AsyncIterable[Track]:
            tracks = await client.tracks(params["track_id"])
            yield tracks.pop()

        result_tracks = single_track()

    elif params["playlist_id"] is not None:
        playlist = await client.playlist(params["playlist_id"])
        if playlist is None:
            msg = f"Playlist {params['playlist_id']} not found"
            raise RuntimeError(msg)

        result_tracks = api.playlist_tracks_gen(
            playlist, client, params["start_offset"]
        )

    else:
        msg = "Invalid ID argument"
        raise ValueError(msg)

    download_config = DownloadConfig(
        quality=TrackQuality(params["quality"]),
        lyrics_format=LyricsFormat(params["lyrics_format"]),
        embed_cover=params["embed_cover"],
        cover_resolution=params["cover_resolution"],
        compatibility_level=params["compatibility_level"],
        download_dir=params["dir"],
        path_pattern=params["path_pattern"],
        unsafe_path=params["unsafe_path"],
        skip_existing=params["skip_existing"],
        start_offset=params["start_offset"],
        max_retries=params["retries"],
        max_concurrency=params["max_concurrency"],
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

    return api.albums_tracks_gen(albums_id_gen(), client)


def create_artist_album_filter(
    artist_id: str, *, only_music: bool, stick_to_artist: bool
) -> Callable[[Album], bool]:
    def album_filter(album: Album) -> bool:
        title = album.title
        if album.id is None or not album.available:
            logger.warning("Альбом не доступен для скачивания", album=title)
        elif only_music and album.meta_type != "music":
            logger.debug("Альбом пропущен т.к. не является музыкальным", album=title)
        elif stick_to_artist and album.artists[0].id != int(artist_id):
            logger.debug("Альбом пропущен из-за флага --stick-to-artist", album=title)
        else:
            return True
        return False

    return album_filter


def validate_url_and_set_element_id(args: dict) -> bool:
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
    if args["url"] is None:
        return True

    parsed_url = urlparse(args["url"])
    path = parsed_url.path
    if match := ARTIST_RE.search(path):
        args["artist_id"] = match.group(1)
    elif match := ALBUM_RE.search(path):
        args["album_id"] = match.group(1)
    elif match := TRACK_RE.search(path):
        args["track_id"] = match.group(1)
    elif match := PLAYLIST_RE.search(path):
        args["playlist_id"] = match.group(1)
    else:
        return False

    return True


click.rich_click.OPTION_GROUPS = {
    "ymd": [
        {
            "name": "Аутентификация",
            "options": ["--token"],
        },
        {
            "name": "Выбор контента",
            "options": [
                "--track-id",
                "--artist-id",
                "--album-id",
                "--playlist-id",
                "--url",
            ],
        },
        {
            "name": "Параметры загрузки",
            "options": [
                "--quality",
                "--cover-resolution",
                "--embed-cover",
                "--lyrics-format",
                "--stick-to-artist",
                "--only-music",
                "--skip-existing",
                "--start-offset",
            ],
        },
        {
            "name": "Параметры сохранения",
            "options": [
                "--compatibility-level",
                "--path-pattern",
                "--dir",
                "--unsafe-path",
            ],
        },
        {
            "name": "Параметры сети",
            "options": [
                "--timeout",
                "--retries",
                "--max-concurrency",
            ],
        },
        {
            "name": "Подсказки",
            "options": [
                "--help",
            ],
        },
    ]
}
