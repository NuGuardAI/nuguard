"""Static scanner fixture; never imports or calls these libraries in tests."""
import io

import fastapi
import pydub
import soundfile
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
