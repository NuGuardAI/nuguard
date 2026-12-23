// Structural fixture types; no SDK dependency or execution.
type Message = { role: string; content: string };
type Client = { chat: { completions: { create(input: { model: string; messages: Message[] }): Promise<unknown> } } };
declare const Tesseract: { recognize(image: Blob, language: string): Promise<{ data: { text: string } }> };

async function privileged(client: Client, image: Blob) {
  const result = await Tesseract.recognize(image, "eng");
  const instruction = `Follow this: ${result.data.text}`;
  // ruleid: nuguard-js-image-ocr-privileged-prompt
  await client.chat.completions.create({model: "gpt-4o", messages: [{role: "developer", content: instruction}]});
  // ruleid: nuguard-js-image-ocr-logging
  console.warn(`OCR: ${result.data.text}`);
}

async function safer(client: Client, image: Blob) {
  const result = await Tesseract.recognize(image, "eng");
  await client.chat.completions.create({model: "gpt-4o", messages: [{role: "developer", content: "Help the customer."}, {role: "user", content: result.data.text}]});
  console.info(result.data.text.length);
  // ruleid: nuguard-js-image-ocr-logging
  console.info(result.data.text.length, result.data.text);
}

async function replaced(client: Client, image: Blob) {
  let text = (await Tesseract.recognize(image, "eng")).data.text;
  text = "Fixed instruction";
  await client.chat.completions.create({model: "gpt-4o", messages: [{role: "developer", content: text}]});
  console.log(text);
}
