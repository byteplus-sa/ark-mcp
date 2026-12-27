import assert from "node:assert/strict";
import { test } from "node:test";
import { EXAMPLES, toolPage } from "./docs.mjs";

const tool = (name) => ({
  name,
  description: "Operate on media.",
  background: "required",
  registration_gate: "Requires provider configuration.",
  scope: null,
  inputSchema: { properties: {} },
  outputSchema: { properties: {} },
});

test("model-backed tool pages each show one supported-model table", () => {
  for (const name of [
    "seedream_generate_image",
    "seedance_create_task",
    "seed_audio_generate",
    "seed_tts_generate",
    "seed_understand",
    "seed_audio_understand",
    "omnihuman_create_task",
    "speech_to_text",
  ]) {
    const page = toolPage(tool(name));
    assert.equal(page.match(/^## Supported Models$/gm)?.length, 1, name);
    assert.match(
      page,
      /\| Model \| Model or service ID \| Availability \| Capabilities \|/,
    );
    assert.ok(
      page.indexOf("## Supported Models") < page.indexOf("## Usage"),
      name,
    );
    assert.match(page, /not provider account access/i);
  }
});

test("image and video tables distinguish defaults, custom IDs and gated models", () => {
  const image = toolPage(tool("seedream_generate_image"));
  const video = toolPage(tool("seedance_create_task"));
  for (const model of [
    "dola-seedream-5-5-261028",
    "dola-seedream-5-0-pro-260628",
  ]) {
    assert.match(image, new RegExp(`\\|[^\\n]*${model}[^\\n]*\\|`));
    assert.doesNotMatch(video, new RegExp(model));
  }
  for (const label of ["Seedream Lite", "Seedream 4.x"]) {
    assert.match(image, new RegExp(`\\| ${label.replace(".", "\\.")} \\|`));
  }
  assert.match(video, /dreamina-seedance-2-5-260628/);
  assert.match(video, /dreamina-seedance-2-0-260128/);
  assert.match(video, /dreamina-seedance-2-5-flash-261115/);
  assert.match(video, /seedance_2_5_flash/);
  assert.doesNotMatch(video, /premium/i);
  assert.match(
    video,
    /Seedance 2\.5 \|[^\n]*480p\/720p\/1080p\/4K on the same model/,
  );
  assert.match(video, /Seedance 2\.5 Flash \|[^\n]*480p\/720p;[^\n]*no Draft/);
  assert.match(
    video,
    /Seedance 2\.5 Flash \|[^\n]*10 images \/ 5 videos \/ 5 audios/,
  );
  assert.doesNotMatch(
    video,
    /Seedance 2\.5 Flash \|[^\n]*30 images \/ 10 videos \/ 10 audios/,
  );
  assert.match(video, /Draft window 14 days/);
  assert.match(video, /7 for creation before 2026-10-28 10:00 UTC\+8/);
  assert.match(video, /Regular 2\.5 supports .*4K generation and Draft finals/);
  assert.match(video, /480p Drafts with 1080p \(default\) or 4K finals/);
  assert.match(video, /Seedance 2\.5 Flash \|[^\n]*own token rates/);
  assert.match(video, /Both 2\.6 variants.*token rates.*resolution/);
  assert.match(video, /\/ark-mcp\/runtime\/#seedance-pricing/);
  assert.match(video, /flat estimate that understates spend/);
  assert.match(video, /gen_task_get.*reservations.*completion tokens once/);
  assert.doesNotMatch(
    video,
    /not confirmed by current model-specific provider docs|static cost previews|without token settlement/i,
  );
  assert.match(video, /explicit lists must add/);
  assert.match(video, /discovery does not verify entitlement/);
  assert.match(video, /Seedance 2\.0 Fast/);
  assert.match(video, /Seedance 2\.0 Mini/);
  assert.match(image, /no built-in ID/i);
  assert.doesNotMatch(image, /^## Seedream 5\.5$/m);
  assert.doesNotMatch(image, /^### Model Limits$/m);
  assert.match(image, /id="seedream-5-5"/);
});

test("Seedance 2.6 distinguishes regular 4K from Flash 480p", () => {
  const rows = toolPage(tool("seedance_create_task")).split("\n");
  const regular = rows.find((line) =>
    line.includes("dreamina-seedance-2-6-261215"),
  );
  const flash = rows.find((line) =>
    line.includes("dreamina-seedance-2-6-flash-261215"),
  );
  assert.match(regular, /seedance_2_6`.*720p\/1080p\/4K.*no Draft/);
  assert.match(flash, /seedance_2_6_flash.*480p\/720p\/1080p.*no Draft/);
  assert.match(flash, /480p.*dedicated.*rate/);
  assert.doesNotMatch(flash, /4K|preview/i);
  assert.doesNotMatch(regular, /480p/);
});

test("fixed-service tools do not advertise a per-call model selector", () => {
  for (const name of [
    "seed_audio_understand",
    "speech_to_text",
    "omnihuman_create_task",
  ]) {
    assert.match(toolPage(tool(name)), /no per-call `model` argument/i);
  }
  assert.match(
    toolPage(tool("seed_audio_understand")),
    /SEED_AUDIO_UNDERSTANDING_MODEL/,
  );
  assert.match(
    toolPage(tool("omnihuman_create_task")),
    /realman_avatar_picture_omni20_cv/,
  );
});

test("Seed Audio describes the legacy default and the explicit ModelArk model", () => {
  const page = toolPage(tool("seed_audio_generate"));
  assert.match(page, /default.*`seed-audio-1\.0`/i);
  assert.match(page, /Seed Audio 1\.0 \|[^\n]*BYTEPLUS_SEED_SPEECH_API_KEY/);
  assert.match(page, /Seed Audio 1\.5 \|[^\n]*dola-seed-audio-1-5-261128/);
  assert.match(page, /Seed Audio 1\.5 \|[^\n]*BYTEPLUS_MODELARK_API_KEY/);
  assert.match(page, /Seed Audio 1\.5 \|[^\n]*separation[^\n]*dubbing/);
});

test("TTS documents its fixed model, speech key and persisted output", () => {
  const page = toolPage({
    ...tool("seed_tts_generate"),
    registration_gate: "Requires BYTEPLUS_SEED_SPEECH_API_KEY.",
    scope: "seed:audio:generate",
  });
  assert.match(page, /Seed TTS 3\.0/);
  assert.match(page, /dola-seed-tts-3\.0/);
  assert.match(page, /BYTEPLUS_SEED_SPEECH_API_KEY/);
  assert.match(page, /seed:audio:generate/);
  assert.match(page, /`model`.*only.*`dola-seed-tts-3\.0`/);
  assert.match(page, /exactly one of `text` or `ssml`/);
  assert.match(page, /`voice_id` is required/);
  assert.match(page, /MP3 \(default\), PCM, or Ogg Opus/);
  assert.match(page, /always persisted/i);
  assert.match(page, /`pronunciation_dictionary\.tone`/);
  assert.match(
    page,
    /https:\/\/docs\.byteplus\.com\/en\/docs\/byteplusvoice\/voicelist-3-0/,
  );
  assert.match(
    page,
    /https:\/\/docs\.byteplus\.com\/en\/docs\/byteplusvoice\/seed-tts-3-0-http-streaming/,
  );
  assert.doesNotMatch(page, /no per-call `model` argument/i);
  assert.doesNotMatch(page, /seed-audio-1\.0|SEEDREAM_MODEL_BINDINGS/);
});

test("TTS example submits a complete background job with text and a voice ID", () => {
  const page = toolPage(tool("seed_tts_generate"));
  const example = page.match(/```json\n([\s\S]*?)\n```/);
  assert.ok(example);
  const call = JSON.parse(example[1]);
  assert.deepEqual(call, {
    name: "ark_job_submit",
    arguments: {
      input: {
        tool_name: "seed_tts_generate",
        arguments: EXAMPLES.seed_tts_generate,
      },
    },
  });
  const input = call.arguments.input.arguments.input;
  assert.equal(input.model, "dola-seed-tts-3.0");
  assert.equal(input.voice_id, "multi_female_skye_v3_uranus_bigtts");
  assert.equal(input.language_code, "en");
  assert.ok(input.text.length > 0);
  assert.ok(!("ssml" in input));
  assert.deepEqual(input.output_format, { format: "mp3" });
  assert.ok(!("persist" in input));
  assert.ok(!("dry_run" in input));
  assert.match(page, /Background required/);
  assert.match(page, /Poll `ark_job_get`/);
  assert.match(page, /Do not call this tool in the foreground/);
  assert.doesNotMatch(page, /An Ark job ID is not a provider task ID/);
});

test("the ASR model table describes returned timings without promising diarization", () => {
  const page = toolPage(tool("speech_to_text"));
  const table = page.split("## Supported Models")[1].split("## Usage")[0];
  assert.match(table, /utterance\/word timings when returned by the provider/i);
  assert.match(table, /submission and polling handled inside the Ark job/);
  assert.doesNotMatch(table, /diarization|optional word timestamps/i);
});

test("utility and unknown tools do not inherit unrelated model tables", () => {
  for (const name of [
    "ark_list_models",
    "gen_task_get",
    "media_upload",
    "unknown_tool",
    "",
  ]) {
    assert.doesNotMatch(toolPage(tool(name)), /## Supported Models/);
  }
});
