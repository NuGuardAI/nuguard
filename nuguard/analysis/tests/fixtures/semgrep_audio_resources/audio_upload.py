"""Static scanner fixture; never imports or calls these libraries in tests."""
import io
from typing import Annotated, Optional

import fastapi
import pydub
import soundfile
import soundfile as sf
from fastapi import File
from starlette.datastructures import UploadFile


async def full_reads(upload: fastapi.UploadFile):
    # ruleid: nuguard-python-audio-upload-full-read
    soundfile.read(io.BytesIO(await upload.read()))
    # ruleid: nuguard-python-audio-upload-full-read
    soundfile.read(io.BytesIO(await upload.read(-1)), dtype="float32")
    # ruleid: nuguard-python-audio-upload-full-read
    pydub.AudioSegment.from_file(io.BytesIO(await upload.read()))
    # ruleid: nuguard-python-audio-upload-full-read
    pydub.AudioSegment.from_file(io.BytesIO(await upload.read(-1)), format="wav")


def synchronous_reads(upload: UploadFile):
    # ruleid: nuguard-python-audio-upload-full-read
    soundfile.read(io.BytesIO(upload.file.read()))
    # ruleid: nuguard-python-audio-upload-full-read
    pydub.AudioSegment.from_file(io.BytesIO(upload.file.read(-1)))


async def full_decodes(upload: fastapi.UploadFile):
    # ruleid: nuguard-python-audio-upload-full-decode
    soundfile.read(upload.file, frames=-1, dtype="float32")
    # ruleid: nuguard-python-audio-upload-full-decode
    soundfile.read(upload.file, -1)
    # ruleid: nuguard-python-audio-upload-full-decode
    soundfile.read(upload.file)


def synchronous_decode(upload: UploadFile):
    # ruleid: nuguard-python-audio-upload-full-decode
    soundfile.read(upload.file)


async def bounded_operations(upload: fastapi.UploadFile):
    soundfile.read(io.BytesIO(await upload.read(4096)), frames=128)
    pydub.AudioSegment.from_file(io.BytesIO(await upload.read(4096)))
    soundfile.read(upload.file, frames=128)
    soundfile.read(upload.file, 128)
    soundfile.read(upload.file, dtype="float32", frames=128)
    await upload.read(4096)


def local_file_processing(path: str):
    soundfile.read(path)
    soundfile.read(path, frames=-1)
    with open(path, "rb") as local:
        soundfile.read(io.BytesIO(local.read()))


def unrelated_upload(upload: UploadFile, local):
    soundfile.read(local.file)
    soundfile.read(io.BytesIO(local.file.read()))
    upload.file.read()


async def unrelated_type(upload: str):
    soundfile.read(upload.file)
    soundfile.read(io.BytesIO(await upload.read()))


async def annotated_upload(upload: Annotated[UploadFile, File()]):
    # ruleid: nuguard-python-audio-upload-full-read
    soundfile.read(io.BytesIO(await upload.read()))
    # ruleid: nuguard-python-audio-upload-full-decode
    soundfile.read(upload.file)


async def optional_upload(upload: Optional[UploadFile]):
    # ruleid: nuguard-python-audio-upload-full-read
    soundfile.read(io.BytesIO(await upload.read()))
    # ruleid: nuguard-python-audio-upload-full-decode
    soundfile.read(upload.file)


async def union_upload(upload: UploadFile | None):
    # ruleid: nuguard-python-audio-upload-full-read
    soundfile.read(io.BytesIO(await upload.read()))
    # ruleid: nuguard-python-audio-upload-full-decode
    soundfile.read(upload.file)


async def dtype_only(upload: UploadFile):
    # ruleid: nuguard-python-audio-upload-full-decode
    sf.read(upload.file, dtype="float32")


async def bounded_with_metadata(upload: Annotated[UploadFile, File()], limit: int):
    sf.read(upload.file, frames=128, dtype="float32")
    sf.read(upload.file, dtype="float32", frames=128)
    sf.read(upload.file, 128, dtype="float32")
    sf.read(upload.file, frames=limit, dtype="float32")
    sf.read(upload.file, limit, dtype="float32")
    soundfile.read(io.BytesIO(await upload.read(4096)))


async def unrelated_container(upload: list[UploadFile]):
    soundfile.read(upload.file, dtype="float32")
    soundfile.read(io.BytesIO(await upload.read()))
