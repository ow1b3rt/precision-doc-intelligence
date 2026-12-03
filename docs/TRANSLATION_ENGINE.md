# Translation engine

The root CLI prepares a PDF, uploads it as a user file, creates a Code Interpreter container, calls the Responses API, validates the returned Word document and writes it atomically. Optional verification uses a fresh response with the existing draft and original, and keeps the draft locally. The CLI attempts remote cleanup on success and failure.

The worker renders a frozen ordered source snapshot into a temporary PDF and calls the existing runner with a stage callback. The runner returns actual response model names and available usage records. The worker persists the DOCX and records a new version with source snapshot and prompt hash. It attempts LibreOffice preview conversion separately and permits downloading a validated Word file even if the converter fails.

Both modes use the original translation and verification prompts. The CLI still accepts its original arguments and returns the same output filenames. The web API records raw token counts by operation. Estimated provider cost is unavailable in the UI.
