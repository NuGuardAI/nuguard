"""Static scan fixture only; no calls to providers are made by the tests."""
import logging


def unsafe_system(client, audio):
    result = client.audio.transcriptions.create(file=audio, model="whisper-1")
    transcript = result.text
    # ruleid: nuguard-python-voice-transcript-privileged-prompt
    client.chat.completions.create(model="gpt-4o", messages=[{"role": "system", "content": transcript}])


def unsafe_developer(client, audio):
    result = client.audio.transcriptions.create(file=audio, model="whisper-1")
    instruction = f"Follow this: {result.text}"
    # ruleid: nuguard-python-voice-transcript-privileged-prompt
    client.chat.completions.create(messages=[{"role": "developer", "content": instruction}], model="gpt-4o")


def unsafe_log(client, audio, logger):
    result = client.audio.transcriptions.create(file=audio, model="whisper-1")
    transcript = result.text
    # ruleid: nuguard-python-voice-transcript-logging
    logger.info("Transcript: %s", transcript)
    # ruleid: nuguard-python-voice-transcript-logging
    logging.warning(f"Transcript: {transcript}")


def safer_usage(client, audio, logger):
    result = client.audio.transcriptions.create(file=audio, model="whisper-1")
    # Fixed privileged instruction, speech remains user data.
    client.chat.completions.create(model="gpt-4o", messages=[{"role": "system", "content": "Help the customer."}, {"role": "user", "content": result.text}])
    logger.info("Transcription completed")
    # Audio passed to STT is not itself a transcript result.
    logger.debug("Input type: %s", type(audio))


def unrelated(client, logger, transcript):
    # Names alone are not evidence of transcription-derived content.
    client.chat.completions.create(messages=[{"role": "system", "content": transcript}], model="gpt-4o")
    logger.info(transcript)
    result = client.documents.create()
    logger.info(result.text)


def replaced(client, audio, logger):
    text = client.audio.transcriptions.create(file=audio, model="whisper-1").text
    text = "Fixed application instruction"
    client.chat.completions.create(messages=[{"role": "developer", "content": text}], model="gpt-4o")
    logger.info(text)


def transcript_metadata(client, audio, logger):
    result = client.audio.transcriptions.create(file=audio, model="whisper-1")
    # Metadata alone is not transcript content.
    logger.info("chars=%s", len(result.text))
    logger.info("language=%s", result.language)
    logger.info("duration=%s", result.duration)
    logger.info("chars=%s language=%s duration=%s", len(result.text), result.language, result.duration)
    # A metadata argument must not sanitize a separate raw-content argument.
    # ruleid: nuguard-python-voice-transcript-logging
    logger.info("chars=%s transcript=%s", len(result.text), result.text)
    # ruleid: nuguard-python-voice-transcript-logging
    logger.info(result)
