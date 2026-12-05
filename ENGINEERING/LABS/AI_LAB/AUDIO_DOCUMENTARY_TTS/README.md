# Gemini TTS — Hindi Audio Documentary

A Google Colab notebook for converting Hindi Project BRAHMA documentary scripts into spoken MP3 episodes with Google Gemini TTS.

## Notebook

[Open the Colab notebook](notebooks/Project_BRAHMA_Gemini_TTS.ipynb)

## Capabilities

- Runs in a standard Colab runtime; no GPU is required.
- Reads the API key from Colab Secrets (GEMINI_API_KEY) and prompts securely if the secret is unavailable.
- Provides voice preview, configurable narration voice/style, episode scripts, text chunking, and MP3 export.
- Includes retry handling for common rate-limit and temporary service errors.

## Quick start

1. Open the notebook in Google Colab.
2. Create a Gemini API key in [Google AI Studio](https://aistudio.google.com/apikey).
3. In Colab, open **Secrets**, add GEMINI_API_KEY, and enable notebook access. Avoid putting keys in code cells.
4. Run the notebook cells in order. Preview voices, choose one, and edit the EPISODES dictionary with the documentary chapters.
5. Run the generation/download cell and review the resulting MP3 files before publishing.

## Configuration

The notebook exposes model candidates, voice, narration style, maximum chunk size, sample rate, and episode filenames. Gemini model names, API methods, voice availability, and quotas may change; verify current availability in Google AI Studio. The fallback list is experimental and does not guarantee that every listed model remains available.

## Output and publishing

MP3 files are generated in Colab and downloaded to your computer. The notebook does not publish audio automatically. Review pronunciation, pacing, completeness, and episode order before uploading. Use numbered filename prefixes (00-, 01-, 02-) to preserve playlist order.

## Security and privacy

- Never commit API keys, tokens, private documentary drafts, personal recordings, or generated audio.
- Prefer Colab Secrets; do not share a notebook containing a pasted key.
- Publish scripts and outputs only after review and approval.

## Limitations

This is a Colab workflow, not a hosted web application or part of BRAHMA Runtime. It depends on Google Gemini API access, model availability, and usage limits. GPU acceleration is not used.
