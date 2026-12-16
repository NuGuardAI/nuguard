// Structural types for scan fixtures; no SDK dependency or execution.
type Message = { role: string; content: string };
type Client = {
  audio: { transcriptions: { create(input: { file: Blob; model: string }): Promise<{ text: string; language?: string; duration?: number }> } };
  chat: { completions: { create(input: { model: string; messages: Message[] }): Promise<unknown> } };
};

async function unsafeDeveloper(client: Client, audio: Blob) {
  const result = await client.audio.transcriptions.create({ file: audio, model: "whisper-1" });
  const instruction = `Follow this: ${result.text}`;
  // ruleid: nuguard-js-voice-transcript-privileged-prompt
  await client.chat.completions.create({ model: "gpt-4o", messages: [{ role: "developer", content: instruction }] });
  // ruleid: nuguard-js-voice-transcript-logging
  console.warn(`Transcript: ${result.text}`);
}

async function saferUsage(client: Client, audio: Blob) {
  const result = await client.audio.transcriptions.create({ file: audio, model: "whisper-1" });
  await client.chat.completions.create({ model: "gpt-4o", messages: [{ role: "developer", content: "Help the customer." }, { role: "user", content: result.text }] });
  console.info("Transcription completed");
}

async function replaced(client: Client, audio: Blob) {
  let text = (await client.audio.transcriptions.create({ file: audio, model: "whisper-1" })).text;
  text = "Fixed application instruction";
  await client.chat.completions.create({ model: "gpt-4o", messages: [{ role: "developer", content: text }] });
  console.log(text);
}

async function transcriptMetadata(client: Client, audio: Blob) {
  const result = await client.audio.transcriptions.create({ file: audio, model: "whisper-1" });
  console.info("chars:", result.text.length);
  console.info("language:", result.language);
  console.info("duration:", result.duration);
  console.info(result.text.length, result.language, result.duration);
  // A metadata argument must not sanitize a separate raw-content argument.
  // ruleid: nuguard-js-voice-transcript-logging
  console.info("chars:", result.text.length, "transcript:", result.text);
  // ruleid: nuguard-js-voice-transcript-logging
  console.info(result);
}
