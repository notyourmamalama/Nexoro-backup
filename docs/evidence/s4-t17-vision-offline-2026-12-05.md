# S4-T17: screen image to the model (offline, 2026-12-05)

**Offline only.** Scripted model, scripted environment backend (it claims `microvm` for the test and isolates nothing),
mock HTTP transport for the two model adapters. No E2B, model call, desktop or external action.

## What changed

- `app/llm/contracts.py`: `Image` (base64 PNG, width, height) on a tool turn.
- Anthropic adapter: image inside its `tool_result`. OpenAI-compatible adapter: a user message right after the tool results.
- `computer.screenshot` returns `frame, width, height, image`; marked as untrusted output.
- Refused: not a PNG, size not matching the PNG header, over 1280x800 or the size cap (`invalid_screenshot`);
  click or type before a screenshot (`screenshot_required`); click outside the screen (`outside_screen`).
- Runner: the image goes to the model only; the step stores `image_sha256`, `image_bytes`, size and the actions.
  Only the newest image is kept in the conversation. The token reservation counts it by area.

## Results

- `tests/test_computer_vision.py`: 12 passed.
  - the model receives the screen and its click is performed
  - only the latest screen stays in the conversation
  - a click the screen does not support is refused (3 cases)
  - an unusable screenshot never reaches the model (4 cases)
  - Anthropic sends the image inside its tool result; OpenAI-compatible sends it after the tool results
  - the token reservation counts the image
- `tests/test_computer_environment.py`: updated for the new screenshot output; passed.
- 42 related non-PostgreSQL test files (including the new one): 884 passed, 1 skipped (`test_conversation_lease_expiry.py:83`).
- After a typing-only fix in the Anthropic adapter: computer, gateway, model and adapter tests, 111 passed.
- ruff and mypy (246 files) clean; `ruff format --check` flags only the pre-existing `tools/mutation/stage_1_2d.py`.

## Limits

- The provider request shapes are not confirmed against a live API. A model without vision is not detected in advance.
- Only the PNG header is checked, not the whole image.
- No image is kept, so a customer cannot view what the agent saw; only its hash and size.
- Superseded the same day: `click` and `type` now need approval (`s4-t17-approval-offline-2026-12-05.md`, E39).
- `computer` is still not registered in production and there is no real environment backend.
- After a task resumes in a new attempt, a new screenshot is needed before acting.
