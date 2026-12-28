// Static scan fixture only; no calls to providers are made by the tests.
async function unsafeSystem(client, audio) {
  const result = await client.audio.transcriptions.create({ file: audio, model: "whisper-1" });
  const transcript = result.text;
  // ruleid: nuguard-js-voice-transcript-privileged-prompt
  await client.chat.completions.create({ model: "gpt-4o", messages: [{ role: "system", content: transcript }] });
}

async function unsafeLog(client, audio) {
  const result = await client.audio.transcriptions.create({ file: audio, model: "whisper-1" });
  // ruleid: nuguard-js-voice-transcript-logging
  console.log("Transcript:", result.text);
}

async function saferUsage(client, audio) {
  const result = await client.audio.transcriptions.create({ file: audio, model: "whisper-1" });
  await client.chat.completions.create({ model: "gpt-4o", messages: [{ role: "system", content: "Help the customer." }, { role: "user", content: result.text }] });
  console.info("Transcription completed");
  console.debug(typeof audio);
}

async function unrelated(client, transcript) {
  await client.chat.completions.create({ model: "gpt-4o", messages: [{ role: "system", content: transcript }] });
  console.log(transcript);
  const result = await client.documents.create();
  console.log(result.text);
}

async function transcriptMetadata(client, audio) {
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
