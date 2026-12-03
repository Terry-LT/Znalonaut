# QuizzTelegramBot

I built this bot so I could practise for uni on my phone. I usually do practice quizzes on my PC, and having them in Telegram lets me study when I'm away from it. I wanted to keep the setup simple, so I run the Python bot on my own computer and use Telegram as its only external service at runtime. The bot keeps quiz progress in memory.

## Run the bot

From the project directory, create a Python virtual environment and install the dependencies. These commands are for Windows PowerShell.

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

Create a bot with `/newbot` in a Telegram chat with `@BotFather`. In the project directory, copy `.ENV_EXAMPLE` to `.env` and replace the placeholder with the token it gives you.

```dotenv
TELEGRAM_BOT_TOKEN=your_bot_token_here
```

Keep the token private. Start the bot with:

```powershell
.\venv\Scripts\python.exe bot.py
```

Keep the bot running on an internet-connected computer while you practise. Restarting it clears quiz progress.

## Practise in Telegram

1. Open a private chat with your bot and send `/start` for instructions.
2. Upload a UTF-8 Markdown (`.md`) or Word (`.docx`) quiz file of 256 KiB or less.
3. Toggle **Shuffle questions** and **Shuffle choices** independently, then tap **Start quiz**. Both settings are off for new uploads, which keeps the file's order.
4. Tap an answer. For questions with several correct answers, select them all and tap **Submit answers**. The bot shows the correct answers after each question and gives you a final score.
5. Tap **Play Again** to return to setup with your previous settings. The bot starts from the original file order and shuffles again wherever enabled. Upload a new file to switch quizzes or send `/cancel` to end the current quiz.

## Commands

- `/start` shows quiz instructions and resumes the quiz if the next message failed to send.
- `/help` shows all available commands.
- `/cancel` ends the current quiz.

## Write a quiz

Give each question at least two choices and bold every correct choice. In Markdown, use `-` or `*` for each choice and leave a blank line between questions.

```markdown
Which data structure uses first-in, first-out ordering?
- Stack
- **Queue**

Which numbers are prime?
- **2**
- 4
- **7**
```

In Word, put each question in its own paragraph, use a bulleted or numbered list for the choices, and apply bold formatting to the full text of each correct answer. Save the document as `.docx`.
