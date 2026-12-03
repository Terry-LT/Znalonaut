# Repository instructions

## Project scope

- This is a self-hosted Telegram bot for practising university quizzes from a phone. Keep Telegram as the only external service at runtime unless the user asks for an integration.
- `bot.py` contains the Markdown and Word parsers, quiz state, Telegram handlers, and polling entry point. `requirements.txt` lists the Python dependencies.
- Keep tokens in the environment or local `.env` file. Use placeholder values in examples and keep tokens and Telegram request URLs out of logs.

## Working on quiz behaviour

- Preserve support for UTF-8 Markdown and Word `.docx` uploads, bold correct choices, and both single-answer and multiple-answer questions when changing parsers or handlers.
- Keep quiz state per user. Preserve sequential update handling and the checks that reject stale buttons when changing callbacks or scoring.
- Keep the original question and choice order available for replay. When shuffling choices, remap every correct choice by index so duplicate choice text and multiple correct answers still grade correctly.
- Update `README.MD` and the `/start` help when changing the upload format or user-facing quiz flow.

## Verification

- Run `python -m py_compile bot.py` from the project directory after changing Python code. Use the virtual environment's interpreter if available.
- For parser changes, exercise `parse_quiz` and `parse_word_quiz` with valid and invalid inputs. Both parsers can be checked locally without polling Telegram.
- For a live smoke test, use a private chat with a test bot. Check upload, single- and multiple-answer scoring, replay, and cancellation as relevant to the change.
