import base64
import hashlib
import hmac
import random
import time
from dataclasses import dataclass
from enum import Enum, auto

from Crypto.Cipher import AES
from strenum import StrEnum
from yandex_music import ClientAsync, Track
from yandex_music.exceptions import NetworkError, UnauthorizedError
from yandex_music.utils.sign_request import DEFAULT_SIGN_KEY


class Container(Enum):
    FLAC = auto()
    MP3 = auto()
    MP4 = auto()


class Codec(Enum):
    FLAC = auto()
    MP3 = auto()
    AAC = auto()


@dataclass(slots=True, frozen=True)
class FileFormat:
    container: Container
    codec: Codec


_CODEC_TO_FILE_FORMAT = {
    "flac": FileFormat(Container.FLAC, Codec.FLAC),
    "flac-mp4": FileFormat(Container.MP4, Codec.FLAC),
    "mp3": FileFormat(Container.MP3, Codec.MP3),
    "aac": FileFormat(Container.MP4, Codec.AAC),
    "he-aac": FileFormat(Container.MP4, Codec.AAC),
    "aac-mp4": FileFormat(Container.MP4, Codec.AAC),
    "he-aac-mp4": FileFormat(Container.MP4, Codec.AAC),
}


class ApiTrackQuality(StrEnum):
    LOW = "lq"
    NORMAL = "nq"
    LOSSLESS = "lossless"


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


async def get_download_info(track: Track, track_quality: ApiTrackQuality, client: ClientAsync) -> TrackDownloadInfo:
    current_timestamp = int(time.time())
    get_file_info_params = {
        "ts": current_timestamp,
        "trackId": track.id,
        "quality": track_quality,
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
        print(f'Cant download: "{get_artists(track)}" - "{track.title}"')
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
