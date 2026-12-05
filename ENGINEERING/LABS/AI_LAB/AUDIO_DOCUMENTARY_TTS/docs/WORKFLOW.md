# Gemini TTS Audio Documentary — Notes

## Workflow

Hindi chapter text is split into bounded chunks, submitted to the configured Gemini TTS endpoint, joined with short pauses, converted from WAV to MP3 with FFmpeg, then previewed and downloaded in Colab.

## Operational notes

- Keep the API key in Colab Secrets under GEMINI_API_KEY.
- Use one consistent voice for a multi-part documentary.
- Keep chapter filenames numerically prefixed for deterministic ordering.
- Model IDs and API request shapes can change; confirm them against current Google AI Studio documentation.
- Rate limits can require pauses or a later retry. A completed run does not guarantee future quota or model availability.

## Release checklist

- [ ] Confirm no credentials or private scripts are embedded in the notebook.
- [ ] Run from a fresh Colab session.
- [ ] Listen through the complete episodes and check pronunciation, clipping, pauses, and order.
- [ ] Review scripts and audio for publication rights and privacy.
- [ ] Upload approved audio to the chosen hosting service; the notebook does not upload or publish automatically.
