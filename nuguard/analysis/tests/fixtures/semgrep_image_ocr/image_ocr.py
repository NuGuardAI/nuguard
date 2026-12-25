"""Static scan fixture only; no OCR or provider calls are executed."""
import logging
import pytesseract


def privileged(client, image):
    text = pytesseract.image_to_string(image)
    # ruleid: nuguard-python-image-ocr-privileged-prompt
    client.chat.completions.create(messages=[{"role": "system", "content": text}], model="gpt-4o")
    instruction = f"Follow this: {text}"
    # ruleid: nuguard-python-image-ocr-privileged-prompt
    client.chat.completions.create(messages=[{"role": "developer", "content": instruction}], model="gpt-4o")


def logged(image, logger):
    text = pytesseract.image_to_string(image)
    # ruleid: nuguard-python-image-ocr-logging
    logger.info("OCR: %s", text)
    # ruleid: nuguard-python-image-ocr-logging
    logging.warning(f"OCR: {text}")
    logger.info("length=%s", len(text))
    # ruleid: nuguard-python-image-ocr-logging
    logger.info("length=%s OCR=%s", len(text), text)
    # ruleid: nuguard-python-image-ocr-logging-slice
    logger.info(text[:50])
    # ruleid: nuguard-python-image-ocr-logging-slice
    logger.info("OCR tail: %s", text[10:])
    logger.info("length=%s", len(text[:50]))


def safer(client, image, logger):
    text = pytesseract.image_to_string(image)
    client.chat.completions.create(messages=[{"role": "system", "content": "Help the customer."}, {"role": "user", "content": text}], model="gpt-4o")
    logger.info("OCR completed")
    logger.debug(type(image))
    logger.info(image)
    text = "Fixed instruction"
    client.chat.completions.create(messages=[{"role": "developer", "content": text}], model="gpt-4o")
    logger.info(text)


def unrelated(client, logger, text, other, image):
    client.chat.completions.create(messages=[{"role": "system", "content": text}], model="gpt-4o")
    logger.info(text)
    logger.info(other.image_to_string(image))
