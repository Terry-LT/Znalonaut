"""Run a Markdown and Word quiz bot using Telegram long polling."""

import logging
import os
import re
from dataclasses import dataclass, field, replace
from html import escape
from io import BytesIO
from pathlib import Path
from random import shuffle
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

LOGGER = logging.getLogger(__name__)
MAX_FILE_BYTES = 256 * 1024
MAX_OPTIONS = 100
OPTION = re.compile(r"[-*]\s+(.*)")
HEADING = re.compile(r"#{1,2}(?:\s+(.*))?")
CORRECT = re.compile(r"\*\*(.+?)\*\*")
WORD_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
WORD_OPTION = re.compile(r"(?:[-*+•]|[0-9]+[.)]|[A-Za-z][.)])\s+")
WORD_FALSE = {"0", "false", "off"}


class QuizFormatError(ValueError):
    """A validation error that can be shown to the uploader."""


@dataclass(frozen=True)
class Question:
    text: str
    options: tuple[str, ...]
    correct_indices: tuple[int, ...]


@dataclass
class Quiz:
    questions: tuple[Question, ...]
    run_id: str = field(default_factory=lambda: uuid4().hex)
    index: int = 0
    score: int = 0
    message_id: int | None = None
    selected: set[int] = field(default_factory=set)
    configuring: bool = False
    shuffle_questions: bool = False
    shuffle_choices: bool = False
    source_questions: tuple[Question, ...] = ()


def prepare_questions(quiz: Quiz) -> tuple[Question, ...]:
    questions = list(quiz.questions)
    if quiz.shuffle_questions:
        shuffle(questions)
    if quiz.shuffle_choices:
        for index, question in enumerate(questions):
            order = list(range(len(question.options)))
            shuffle(order)
            questions[index] = Question(
                question.text,
                tuple(question.options[old_index] for old_index in order),
                tuple(i for i, old_index in enumerate(order) if old_index in question.correct_indices),
            )
    return tuple(questions)


def validated_question(text, options, correct_indices, location):
    if len(text.encode("utf-16-le")) // 2 > 3000:
        raise QuizFormatError(f"{location}: shorten the question to 3000 characters.")
    if not 2 <= len(options) <= MAX_OPTIONS:
        raise QuizFormatError(f"{location}: provide between 2 and {MAX_OPTIONS} options.")
    if not correct_indices:
        raise QuizFormatError(f"{location}: mark at least one correct option in bold.")
    for option in options:
        if not option or len(option.encode("utf-16-le")) // 2 > 512:
            raise QuizFormatError(f"{location}: each option must contain 1 to 512 characters.")
    return Question(text, tuple(options), tuple(correct_indices))


def parse_quiz(markdown: str) -> tuple[Question, ...]:
    questions = []
    question = ""
    question_line = 0
    heading = False
    blank_before_options = False
    options = []
    correct_indices = []

    def finish_question() -> None:
        nonlocal question, heading, blank_before_options
        # A heading without choices can be a document or section title.
        if question and (options or not heading):
            questions.append(validated_question(question, options, correct_indices, f"Line {question_line}"))
        question = ""
        heading = False
        blank_before_options = False
        options.clear()
        correct_indices.clear()

    for line_number, raw_line in enumerate(markdown.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            if options:
                finish_question()
            elif question:
                # Markdown permits a blank line between the prompt and its list.
                blank_before_options = True
            continue

        match = HEADING.fullmatch(line)
        if match:
            finish_question()
            question = (match.group(1) or "").strip()
            question_line = line_number
            heading = True
            continue

        # Strip only leading whitespace so an empty list item still matches.
        match = OPTION.fullmatch(raw_line.lstrip())
        if match:
            if not question:
                raise QuizFormatError(f"Line {line_number}: place a question before its options.")
            option = match.group(1).strip()
            bold = CORRECT.fullmatch(option)
            if bold:
                option = bold.group(1).strip()
                correct_indices.append(len(options))
            if not option or option == "****":
                raise QuizFormatError(f"Line {line_number}: an option is empty.")
            if len(option.encode("utf-16-le")) // 2 > 512:
                raise QuizFormatError(f"Line {line_number}: shorten the option to 512 characters.")
            options.append(option)
            if len(options) > MAX_OPTIONS:
                raise QuizFormatError(f"Line {question_line}: use at most {MAX_OPTIONS} options.")
            continue

        if options:
            raise QuizFormatError(f"Line {line_number}: separate questions with a blank line.")
        if blank_before_options:
            finish_question()
        if question and not heading:
            # Markdown treats consecutive text lines as one paragraph.
            question += " " + line
            continue
        question = line
        question_line = line_number
        heading = False

    finish_question()
    if not questions:
        raise QuizFormatError("No questions found. Add a question followed by its options.")
    return tuple(questions)


def parse_word_quiz(data: bytes | bytearray) -> tuple[Question, ...]:
    try:
        with ZipFile(BytesIO(data)) as archive:
            document = archive.getinfo("word/document.xml")
            if document.file_size > 4 * 1024 * 1024:
                raise QuizFormatError("The Word document contains too much text or formatting.")
            root = ET.fromstring(archive.read(document))
    except (BadZipFile, ET.ParseError, KeyError, RuntimeError, NotImplementedError) as error:
        raise QuizFormatError("Could not read the file. Save it as a Word .docx and try again.") from error

    questions = []
    prompt = ""
    heading = False
    location = ""
    options = []
    correct_indices = []
    for number, paragraph in enumerate(root.findall("w:body/w:p", WORD_NS), start=1):
        pieces = []
        for run in paragraph.findall(".//w:r", WORD_NS):
            bold = run.find("w:rPr/w:b", WORD_NS)
            is_bold = bold is not None and bold.get(f"{{{WORD_NS['w']}}}val") not in WORD_FALSE
            text = "".join(node.text or "" for node in run.findall("w:t", WORD_NS))
            pieces.append((text, is_bold))
        raw_text = "".join(text for text, _ in pieces)
        text = raw_text.lstrip()
        if not text:
            continue
        marker = WORD_OPTION.match(text)
        numbering = paragraph.find("w:pPr/w:numPr", WORD_NS)
        style = paragraph.find("w:pPr/w:pStyle", WORD_NS)
        style_name = style.get(f"{{{WORD_NS['w']}}}val", "") if style is not None else ""
        is_choice = marker or numbering is not None or style_name.startswith(("ListBullet", "ListNumber"))
        if is_choice:
            if not prompt:
                raise QuizFormatError(f"Paragraph {number}: place a question before its options.")
            # Ignore a manually typed list marker when checking for bold answer text.
            offset = len(raw_text) - len(text) + (marker.end() if marker else 0)
            answer_runs = []
            for piece, bold in pieces:
                if piece[offset:].strip():
                    answer_runs.append(bold)
                offset = max(0, offset - len(piece))
            if answer_runs and all(answer_runs):
                correct_indices.append(len(options))
            options.append(text[marker.end():].strip() if marker else text.strip())
        else:
            if prompt and (options or not heading):
                questions.append(validated_question(prompt, options, correct_indices, location))
            prompt = ""
            options.clear()
            correct_indices.clear()
            heading = style_name.startswith("Heading")
            if style_name != "Title":
                prompt, location = text.strip(), f"Paragraph {number}"
    if prompt and (options or not heading):
        questions.append(validated_question(prompt, options, correct_indices, location))
    if not questions:
        raise QuizFormatError("No questions found. Use a question paragraph followed by list items.")
    return tuple(questions)


def question_text(quiz: Quiz) -> str:
    progress = f"Question {quiz.index + 1} of {len(quiz.questions)}"
    prompt = escape(quiz.questions[quiz.index].text)
    return f"🧩 <b>{progress}</b>\n\n{prompt}"


def answer_keyboard(quiz: Quiz) -> InlineKeyboardMarkup:
    question = quiz.questions[quiz.index]
    multiple = len(question.correct_indices) > 1
    prefix = f"quiz:{quiz.run_id}:{quiz.index}:"
    rows = []
    for index, option in enumerate(question.options):
        mark = ("☑ " if index in quiz.selected else "☐ ") if multiple else ""
        rows.append([InlineKeyboardButton(f"{mark}{index + 1}. {option}", callback_data=f"{prefix}{index}")])
    if multiple:
        rows.append([InlineKeyboardButton("Submit answers", callback_data=f"{prefix}submit")])
    return InlineKeyboardMarkup(rows)


def setup_keyboard(quiz: Quiz) -> InlineKeyboardMarkup:
    prefix = f"quiz:{quiz.run_id}:"
    questions = "On" if quiz.shuffle_questions else "Off"
    choices = "On" if quiz.shuffle_choices else "Off"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"Shuffle questions: {questions}", callback_data=f"{prefix}questions")],
        [InlineKeyboardButton(f"Shuffle choices: {choices}", callback_data=f"{prefix}choices")],
        [InlineKeyboardButton("Start quiz", callback_data=f"{prefix}begin")],
    ])


async def send_step(bot, chat_id: int, quiz: Quiz) -> None:
    if quiz.configuring:
        text = f"🧩 <b>Quiz setup</b>\n\nQuestions: {len(quiz.questions)}"
        keyboard = setup_keyboard(quiz)
    elif quiz.index == len(quiz.questions):
        total = len(quiz.questions)
        text = "🏁 <b>Quiz complete</b>\n\n"
        text += f"<b>Score: {quiz.score}/{total} ({quiz.score / total:.0%})</b>"
        text += "\n\nUpload another <code>.md</code> or <code>.docx</code> to try a new quiz."
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("↻ Play Again", callback_data=f"quiz:{quiz.run_id}:retry")]]
        )
    else:
        text = question_text(quiz)
        if len(quiz.questions[quiz.index].correct_indices) > 1:
            text += "\n\nSelect all correct answers, then tap <b>Submit answers</b>."
        keyboard = answer_keyboard(quiz)
    message = await bot.send_message(
        chat_id, text, parse_mode=ParseMode.HTML, reply_markup=keyboard
    )
    quiz.message_id = message.message_id


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    await message.reply_text(
        "🧩 <b>Quiz</b>\n\n"
        "Upload a UTF-8 <code>.md</code> file or a Word <code>.docx</code> to start. "
        "Leave a blank line between questions and give each at least two choices. "
        "Mark the correct choice with double asterisks.\n\n"
        "<pre>What is the capital of France?\n- Berlin\n- **Paris**</pre>\n"
        "In Word, put the choices in a list and bold every correct choice.\n\n"
        "After uploading, choose whether to shuffle questions or choices, then tap <b>Start quiz</b>. "
        "You can change both settings when you play again.\n\n"
        "Use /help to see all commands or /cancel to end your quiz.",
        parse_mode=ParseMode.HTML,
    )
    quiz = context.user_data.get("quiz")
    if quiz and quiz.message_id is None:
        await send_step(context.bot, message.chat_id, quiz)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "<b>Quiz commands</b>\n\n"
        "/start — Show quiz instructions or resume if the next question failed to send.\n"
        "/help — Show this command list.\n"
        "/cancel — End the current quiz.\n\n"
        "Upload a <code>.md</code> or <code>.docx</code> file to start a new quiz.",
        parse_mode=ParseMode.HTML,
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    quiz = context.user_data.pop("quiz", None)
    if quiz is None:
        await message.reply_text("There’s no quiz to cancel. Upload a .md or .docx file to start.")
        return

    if quiz.message_id is not None:
        try:
            await context.bot.edit_message_reply_markup(
                chat_id=message.chat_id, message_id=quiz.message_id, reply_markup=None
            )
        except TelegramError:
            # The callback handler already rejects buttons from canceled quizzes.
            LOGGER.info("Could not remove the canceled quiz keyboard.")
    await message.reply_text("Quiz canceled. Upload a .md or .docx file to start a new one.")


async def upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    document = message.document
    suffix = Path(document.file_name or "").suffix.lower()
    if suffix not in {".md", ".docx"}:
        await message.reply_text("Please upload a Markdown (.md) or Word (.docx) file.")
        return
    try:
        if (document.file_size or 0) > MAX_FILE_BYTES:
            raise QuizFormatError("Please upload a file of 256 KiB or less.")
        remote_file = await document.get_file()
        data = await remote_file.download_as_bytearray()
        if len(data) > MAX_FILE_BYTES:
            raise QuizFormatError("Please upload a file of 256 KiB or less.")
        if suffix == ".docx":
            questions = parse_word_quiz(data)
        else:
            markdown = data.decode("utf-8-sig")
            if not markdown.strip():
                raise QuizFormatError("The Markdown file is empty.")
            questions = parse_quiz(markdown)
    except UnicodeDecodeError:
        await message.reply_text("Save the Markdown file as UTF-8 and upload it again.")
        return
    except QuizFormatError as error:
        await message.reply_text(str(error))
        return
    except TelegramError:
        await message.reply_text("Telegram could not download the file. Please upload it again.")
        return

    quiz = Quiz(questions, configuring=True)
    await send_step(context.bot, message.chat_id, quiz)
    context.user_data["quiz"] = quiz


async def answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    message = query.message
    quiz = context.user_data.get("quiz")
    _, run_id, *action = query.data.split(":")
    if (
        quiz is None
        or message is None
        or message.chat.type != "private"
        or message.message_id != quiz.message_id
        or run_id != quiz.run_id
    ):
        await query.answer("This button has expired. Use the latest quiz message.")
        return

    if quiz.configuring and action in (["questions"], ["choices"]):
        await query.answer()
        if action == ["questions"]:
            updated = replace(quiz, shuffle_questions=not quiz.shuffle_questions)
        else:
            updated = replace(quiz, shuffle_choices=not quiz.shuffle_choices)
        await query.edit_message_reply_markup(reply_markup=setup_keyboard(updated))
        context.user_data["quiz"] = updated
        return

    next_quiz = None
    if quiz.configuring and action == ["begin"]:
        next_quiz = Quiz(
            prepare_questions(quiz),
            shuffle_questions=quiz.shuffle_questions,
            shuffle_choices=quiz.shuffle_choices,
            source_questions=quiz.questions,
        )
    elif not quiz.configuring and action == ["retry"] and quiz.index == len(quiz.questions):
        next_quiz = Quiz(
            quiz.source_questions,
            configuring=True,
            shuffle_questions=quiz.shuffle_questions,
            shuffle_choices=quiz.shuffle_choices,
        )
    if next_quiz is not None:
        await query.answer()
        await send_step(context.bot, message.chat_id, next_quiz)
        context.user_data["quiz"] = next_quiz
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except TelegramError:
            LOGGER.info("Could not remove the previous quiz keyboard.")
        return

    if quiz.configuring or len(action) != 2 or quiz.index >= len(quiz.questions) or action[0] != str(quiz.index):
        await query.answer("This button has expired. Use the latest quiz message.")
        return
    question = quiz.questions[quiz.index]
    multiple = len(question.correct_indices) > 1
    if action[1] == "submit":
        if not multiple or not quiz.selected:
            await query.answer("Select at least one answer first.")
            return
        selected = quiz.selected
    else:
        option_index = int(action[1])
        if option_index >= len(question.options):
            await query.answer("That option is unavailable.")
            return
        if multiple:
            await query.answer()
            quiz.selected.symmetric_difference_update({option_index})
            try:
                await query.edit_message_reply_markup(reply_markup=answer_keyboard(quiz))
            except TelegramError:
                quiz.selected.symmetric_difference_update({option_index})
                raise
            return
        selected = {option_index}
    await query.answer()
    correct = selected == set(question.correct_indices)
    feedback = "✅ <b>Correct</b>" if correct else "❌ <b>Incorrect</b>"
    answer_text = "\n".join(f"{i + 1}. {question.options[i]}" for i in question.correct_indices)
    if len(answer_text.encode("utf-16-le")) // 2 > 950:
        answer_text = "Choices " + ", ".join(str(i + 1) for i in question.correct_indices)
    label = "Correct answers" if multiple else "Correct answer"
    feedback += f"\n{label}\n{escape(answer_text)}"
    # Commit the answer once. If sending the next step fails, /start can resume it.
    rendered = f"{question_text(quiz)}\n\n{feedback}"
    quiz.score += int(correct)
    quiz.index += 1
    quiz.selected.clear()
    quiz.message_id = None
    try:
        await query.edit_message_text(rendered, parse_mode=ParseMode.HTML, reply_markup=None)
    except TelegramError:
        await context.bot.send_message(message.chat_id, rendered, parse_mode=ParseMode.HTML)
    await send_step(context.bot, message.chat_id, quiz)


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Log the exception type without including Telegram request URLs or tokens.
    LOGGER.error("Telegram update failed (%s)", type(context.error).__name__)
    if isinstance(update, Update) and update.effective_chat:
        try:
            await context.bot.send_message(
                update.effective_chat.id,
                "Something went wrong. Use /start to resume, or upload your quiz again.",
            )
        except TelegramError:
            LOGGER.warning("Could not send an error notice.")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv(Path(__file__).with_name(".env"), override=False, interpolate=False)
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN in .env to the token you received from @BotFather.")

    # Process updates sequentially so rapid clicks cannot score the same answer twice.
    app = Application.builder().token(token).concurrent_updates(False).build()
    app.add_handler(CommandHandler("start", start, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("help", help_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("cancel", cancel, filters=filters.ChatType.PRIVATE))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.Document.ALL, upload))
    app.add_handler(CallbackQueryHandler(
        answer,
        pattern=r"^quiz:[a-f0-9]{32}:(?:begin|questions|choices|retry|[0-9]{1,6}:(?:[0-9]{1,2}|submit))$",
    ))
    app.add_error_handler(handle_error)
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()
