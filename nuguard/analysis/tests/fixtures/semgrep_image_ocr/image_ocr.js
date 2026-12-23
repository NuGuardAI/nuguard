// Static scan fixture only; no OCR or provider calls are executed.
import Tesseract from "tesseract.js";

async function privileged(client, image) {
  const result = await Tesseract.recognize(image, "eng");
  const text = result.data.text;
  // ruleid: nuguard-js-image-ocr-privileged-prompt
  await client.chat.completions.create({model: "gpt-4o", messages: [{role: "system", content: text}]});
}

async function logged(image) {
  const result = await Tesseract.recognize(image, "eng");
  // ruleid: nuguard-js-image-ocr-logging
  console.log("OCR:", result.data.text);
  console.info("length:", result.data.text.length);
  // ruleid: nuguard-js-image-ocr-logging
  console.info("length:", result.data.text.length, "OCR:", result.data.text);
  // ruleid: nuguard-js-image-ocr-logging
  console.info(result);
}

async function safer(client, image) {
  const result = await Tesseract.recognize(image, "eng");
  await client.chat.completions.create({model: "gpt-4o", messages: [{role: "system", content: "Help the customer."}, {role: "user", content: result.data.text}]});
  console.info("OCR completed");
  console.debug(typeof image);
  console.log(image);
}

async function unrelated(client, text, other, image) {
  await client.chat.completions.create({model: "gpt-4o", messages: [{role: "system", content: text}]});
  console.log(text);
  const result = await other.recognize(image, "eng");
  console.log(result.data.text);
}
