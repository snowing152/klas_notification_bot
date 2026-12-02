import logging

from aiogram import Dispatcher, F, types
from aiogram.filters import Command
from aiogram.exceptions import TelegramBadRequest

from app.strings import Strings
from app.keyboards import (
    create_language_keyboard,
    create_login_klas_keyboard,
    create_settings_keyboard,
)
from app.database.database import (
    get_user,
    get_user_settings,
    mark_announcement_seen,
    update_user_settings,
)
from app.services.announcements import ANNOUNCEMENTS
from app.utils.language_utils import get_user_language_with_fallback


# Callback data -> the column it flips. Every entry is a plain on/off switch,
# which is why one handler covers the whole screen.
TOGGLES = {
    "settings_new": "new_assignment_alerts",
    "settings_deadline": "deadline_alerts",
    "settings_urgent": "urgent_thresholds_only",
    "settings_quiet": "quiet_hours",
}


async def cmd_settings(message: types.Message):
    try:
        user_lang = await get_user_language_with_fallback(message)
        logging.info(f"User {message.from_user.id} used /settings command")

        user_id = str(message.from_user.id)
        # Preferences are only kept for a registered user, so an unregistered
        # one gets the way in rather than an error.
        if await get_user(user_id) is None:
            await message.answer(
                Strings.get("need_to_register", user_lang),
                reply_markup=create_login_klas_keyboard(user_lang),
            )
            return

        settings_row = await get_user_settings(user_id)
        if settings_row is None:
            await message.answer(Strings.get("unexpected_error", user_lang))
            return

        await message.answer(
            Strings.get("settings_header", user_lang),
            reply_markup=create_settings_keyboard(user_lang, settings_row),
        )
    except Exception as e:
        logging.error(f"Error in cmd_settings: {e}")
        await message.answer(Strings.get("unexpected_error", user_lang))


async def process_settings_callback(callback_query: types.CallbackQuery):
    try:
        user_lang = await get_user_language_with_fallback(callback_query)
        user_id = str(callback_query.from_user.id)

        if callback_query.data == "settings_language":
            await callback_query.message.edit_text(
                Strings.get("language_choice", user_lang),
                reply_markup=create_language_keyboard(),
            )
            await callback_query.answer()
            return

        field = TOGGLES.get(callback_query.data)
        if field is None:
            await callback_query.answer()
            return

        if await get_user(user_id) is None:
            await callback_query.message.answer(
                Strings.get("need_to_register", user_lang),
                reply_markup=create_login_klas_keyboard(user_lang),
            )
            await callback_query.answer()
            return

        settings_row = await get_user_settings(user_id)
        if settings_row is None:
            await callback_query.answer()
            return

        await update_user_settings(user_id, **{field: not getattr(settings_row, field)})
        settings_row = await get_user_settings(user_id)

        try:
            await callback_query.message.edit_text(
                Strings.get("settings_header", user_lang),
                reply_markup=create_settings_keyboard(user_lang, settings_row),
            )
        except TelegramBadRequest as e:
            # Telegram rejects an edit that changes nothing; the keyboard did
            # change here, so this only fires on a double tap. Any other
            # refusal means the user saw no update and goes to the handler's
            # error path.
            if "message is not modified" not in str(e):
                raise

        await callback_query.answer()
    except Exception as e:
        logging.error(f"Error in process_settings_callback: {e}")
        await callback_query.answer()


async def process_announcement_callback(callback_query: types.CallbackQuery):
    """The buttons under an announcement: opt in/out, or "already did it"."""
    try:
        user_lang = await get_user_language_with_fallback(callback_query)
        data = callback_query.data

        if data.startswith("announce_done_"):
            await _silence_follow_ups(callback_query, data.removeprefix("announce_done_"))
            # Keep the text: it still says where and until when.
            try:
                await callback_query.message.edit_reply_markup(reply_markup=None)
            except TelegramBadRequest as e:
                # A double tap: the first tap already removed the button.
                if "message is not modified" not in str(e):
                    raise
            await callback_query.answer(Strings.get("announcement_done", user_lang))
            return

        if data.startswith("announce_on_"):
            key, enable = data.removeprefix("announce_on_"), True
        elif data.startswith("announce_off_"):
            key, enable = data.removeprefix("announce_off_"), False
        else:
            await callback_query.answer()
            return

        setting = ANNOUNCEMENTS.get(key, {}).get("setting")
        if setting:
            await update_user_settings(
                str(callback_query.from_user.id), **{setting: enable}
            )

        await callback_query.message.edit_text(
            Strings.get(
                "announcement_enabled" if enable else "announcement_dismissed",
                user_lang,
            )
        )
        await callback_query.answer()
    except Exception as e:
        logging.error(f"Error in process_announcement_callback: {e}")
        await callback_query.answer()


async def _silence_follow_ups(callback_query: types.CallbackQuery, key: str) -> None:
    """Mark the announcement's follow-up reminders as seen for this user."""
    user_id = str(callback_query.from_user.id)
    for silenced in ANNOUNCEMENTS.get(key, {}).get("silences", ()):
        # mark_announcement_seen is idempotent, so a double tap needs no check.
        if not await mark_announcement_seen(user_id, silenced):
            logging.error(f"Could not silence {silenced} for {user_id}")


def register_handlers(dp: Dispatcher):
    dp.message.register(cmd_settings, Command("settings"))
    # Registered with a filter and before callbacks.py, whose handler takes
    # every callback query that reaches it.
    dp.callback_query.register(
        process_settings_callback, F.data.startswith("settings_")
    )
    dp.callback_query.register(
        process_announcement_callback, F.data.startswith("announce_")
    )
