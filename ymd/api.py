import base64
import hashlib
import hmac
import secrets
import time
import typing
from dataclasses import dataclass
from enum import Enum, auto

from Crypto.Cipher import AES
from strenum import StrEnum
from yandex_music import Client, Track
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


@dataclass
class FileFormat:
    container: Container
    codec: Codec


FILE_FORMAT_MAPPING = {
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


@dataclass
class CustomDownloadInfo:
    quality: str
    file_format: FileFormat
    urls: list[str]
    decryption_key: str
    bitrate: int


def get_download_info(track: Track, quality: ApiTrackQuality) -> CustomDownloadInfo:
    client = typing.cast("Client | None", track.client)

    if client is None:
        msg = "No client in track"
        raise RuntimeError(msg)

    timestamp = int(time.time())
    params = {
        "ts": timestamp,
        "trackId": track.id,
        "quality": quality,
        "codecs": ",".join(FILE_FORMAT_MAPPING.keys()),
        "transports": "encraw",
    }
    hmac_sign = hmac.new(
        DEFAULT_SIGN_KEY.encode(),
        "".join(str(e) for e in params.values()).replace(",", "").encode(),
        hashlib.sha256,
    )
    sign = base64.b64encode(hmac_sign.digest()).decode()[:-1]
    params["sign"] = sign

    try:
        resp = client.request.get(
            "https://api.music.yandex.net/get-file-info",
            params=params,
        )
    except NetworkError, UnauthorizedError:
        print(f'Cant download: "{get_artists(track)}" - "{track.title}"')
        raise
    resp = typing.cast("dict", resp)
    download_info = resp["downloadInfo"]
    raw_codec = download_info["codec"]
    file_format = FILE_FORMAT_MAPPING.get(raw_codec)
    if file_format is None:
        msg = f"Unknown codec: {raw_codec}"
        raise ValueError(msg)
    return CustomDownloadInfo(
        quality=download_info["quality"],
        file_format=file_format,
        urls=download_info["urls"],
        bitrate=download_info["bitrate"],
        decryption_key=download_info.get("key"),
    )


def download_track(client: Client, download_info: CustomDownloadInfo) -> bytes:
    data = client.request.retrieve(secrets.choice(download_info.urls))
    if decryption_key := download_info.decryption_key:
        data = decrypt_data(data, decryption_key)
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
