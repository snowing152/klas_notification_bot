import asyncio
import logging
from datetime import datetime

from app.bot import bot
from app.database.database import (
    get_all_users,
    get_user_language,
    has_seen_announcement,
    mark_announcement_seen,
)
from app.keyboards import create_announcement_keyboard, create_done_keyboard
from app.strings import Strings, Language
from app.utils import timezone


# Feature announcements, keyed so a redeploy cannot repeat one and a user who
# registers later still gets it. Each entry names the string to send and, for
# an opt-in feature, the user_settings column its buttons switch:
#
#   "timetable_v1": {"text_key": "announce_timetable", "setting": "timetable_reminders"}
#
# An entry without "setting" is sent as plain text, with no buttons.
#
# A dated entry also carries "start" and/or "end" (naive Seoul time, like
# timezone.now()): it goes out only while start <= now < end. The end matters as
# much as the start - a bot that was down all day must not send yesterday's
# "1 day left" today. Dated entries are picked up by every notification cycle,
# not only at startup.
#
# An entry with "silences" gets a single "already did it" button, which marks
# those keys as seen for the user who tapped it: a way to stop the follow-up
# reminders of a campaign.
ANNOUNCEMENTS: dict[str, dict] = {
    # Temporary: the 2026 fall lecture evaluation (강의평가), 2026-12-01 ~ 12-14.
    # Without it KLAS hides the course's grade on the web during 12-22 ~ 12-26.
    # Delete these three entries and their strings after 2026-12-15.
    "lecture_eval_2026_2": {
        "text_key": "lecture_eval_announce",
        "start": datetime(2026, 12, 1),
        # Ends where the reminders begin, so nobody gets two messages at once.
        "end": datetime(2026, 12, 13),
        "silences": ("lecture_eval_2026_2_d1", "lecture_eval_2026_2_d0"),
    },
    "lecture_eval_2026_2_d1": {
        "text_key": "lecture_eval_last_day_tomorrow",
        "start": datetime(2026, 12, 13, 10, 0),
        "end": datetime(2026, 12, 14),
        "silences": ("lecture_eval_2026_2_d1", "lecture_eval_2026_2_d0"),
    },
    "lecture_eval_2026_2_d0": {
        "text_key": "lecture_eval_last_day_today",
        "start": datetime(2026, 12, 14, 10, 0),
        "end": datetime(2026, 12, 15),
        "silences": ("lecture_eval_2026_2_d1", "lecture_eval_2026_2_d0"),
    },
}

# Telegram starts refusing bulk sends past ~30 messages a second.
SEND_DELAY_SECONDS = 0.1

# (user_id, key) pairs this process has delivered. The database is the record;
# this is the fallback for when writing that record fails, so a locked or full
# database costs one repeat after a restart, not one every cycle.
_sent_this_process: set[tuple[str, str]] = set()

# The startup task and the notification cycle both call announce_pending. Two
# runs at once would both pass the "seen" check and send the same message.
_announce_lock = asyncio.Lock()


def is_due(announcement: dict, now: datetime) -> bool:
    """Whether a (possibly dated) announcement may be sent at `now`."""
    start = announcement.get("start")
    end = announcement.get("end")
    return (start is None or start <= now) and (end is None or now < end)


def announcement_keyboard(announcement: dict, key: str, user_lang: Language):
    """The buttons under an announcement, or None for plain text."""
    if announcement.get("setting"):
        return create_announcement_keyboard(user_lang, key)
    if announcement.get("silences"):
        return create_done_keyboard(user_lang, key)
    return None


async def announce_pending() -> int:
    """Send every due announcement no one has seen yet. Returns how many went out.

    Runs at startup, so a deploy that adds an entry above tells everyone about
    the feature once, without a manual /notify, and again every notification
    cycle, so a dated entry goes out on its day. A call made while another run
    is still sending returns 0 at once: the running one covers the same work.
    """
    if _announce_lock.locked():
        return 0
    async with _announce_lock:
        return await _send_due_announcements()


async def _send_due_announcements() -> int:
    due = {key: a for key, a in ANNOUNCEMENTS.items() if is_due(a, timezone.now())}
    if not due:
        return 0

    try:
        users = await get_all_users()
    except Exception as e:
        logging.error(f"Could not read users for announcements: {e}")
        return 0

    sent = 0
    for key, announcement in due.items():
        for user in users:
            # Checked per user: a long run must not carry an entry past its
            # end, where "tomorrow is the last day" would already be wrong.
            if not is_due(announcement, timezone.now()):
                logging.info(f"Announcement {key} closed during the run")
                break
            try:
                if await _send_one(user.user_id, key, announcement):
                    sent += 1
                    await asyncio.sleep(SEND_DELAY_SECONDS)
            except Exception as e:
                logging.error(f"Could not announce {key} to {user.user_id}: {e}")

    if sent:
        logging.info(f"Announcements sent: {sent}")
    return sent


async def _send_one(user_id: str, key: str, announcement: dict) -> bool:
    """Send one announcement to one user unless they have it. True if it went out."""
    if (user_id, key) in _sent_this_process:
        return False
    user_lang = await get_user_language(user_id) or Language.EN
    # Read as late as possible: an "already did it" tap can land during the run.
    if await has_seen_announcement(user_id, key):
        return False

    await bot.send_message(
        chat_id=user_id,
        text=Strings.get(announcement["text_key"], user_lang),
        reply_markup=announcement_keyboard(announcement, key, user_lang),
    )
    _sent_this_process.add((user_id, key))
    # Marked after the send, so a user Telegram refused is offered the
    # announcement again on the next run.
    if not await mark_announcement_seen(user_id, key):
        logging.error(
            f"Sent {key} to {user_id} but could not record it; "
            "it may repeat once after a restart"
        )
    return True
