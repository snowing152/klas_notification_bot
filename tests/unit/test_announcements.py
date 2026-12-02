import pytest

from app.database.database import (
    has_seen_announcement,
    mark_announcement_seen,
    save_user,
)
from app.services import announcements
from app.strings import Language, Strings


class FakeBot:
    def __init__(self, fail_for=None):
        self.sent = []
        self.fail_for = fail_for

    async def send_message(self, chat_id, text, reply_markup=None):
        if chat_id == self.fail_for:
            raise RuntimeError("blocked by the user")
        self.sent.append((chat_id, text, reply_markup))


@pytest.fixture
def entry(monkeypatch):
    # The whole table is replaced, not added to: real dated entries that happen
    # to be due on the day the suite runs would otherwise be sent as well.
    monkeypatch.setattr(
        announcements,
        "ANNOUNCEMENTS",
        {"urgent_v1": {"text_key": "settings_header", "setting": "urgent_thresholds_only"}},
    )
    monkeypatch.setattr(announcements, "SEND_DELAY_SECONDS", 0)


@pytest.mark.asyncio
async def test_nothing_is_sent_without_announcements(monkeypatch):
    monkeypatch.setattr(announcements, "ANNOUNCEMENTS", {})
    bot = FakeBot()
    monkeypatch.setattr(announcements, "bot", bot)

    assert await announcements.announce_pending() == 0
    assert bot.sent == []


@pytest.mark.asyncio
async def test_every_user_hears_about_a_feature_once(monkeypatch, entry):
    bot = FakeBot()
    monkeypatch.setattr(announcements, "bot", bot)
    await save_user("1", "2020000001", "enc", Language.EN)
    await save_user("2", "2020000002", "enc", Language.RU)

    assert await announcements.announce_pending() == 2
    assert sorted(chat_id for chat_id, _, _ in bot.sent) == ["1", "2"]
    assert bot.sent[0][2] is not None, "an opt-in feature needs its buttons"

    # A redeploy runs this again and must stay quiet
    assert await announcements.announce_pending() == 0
    assert len(bot.sent) == 2


@pytest.mark.asyncio
async def test_a_user_who_already_saw_it_is_skipped(monkeypatch, entry):
    bot = FakeBot()
    monkeypatch.setattr(announcements, "bot", bot)
    await save_user("1", "2020000001", "enc", Language.EN)
    await mark_announcement_seen("1", "urgent_v1")

    assert await announcements.announce_pending() == 0


@pytest.mark.asyncio
async def test_a_failed_send_is_retried_next_start(monkeypatch, entry):
    """A user who was offline, or who blocked and unblocked the bot."""
    bot = FakeBot(fail_for="1")
    monkeypatch.setattr(announcements, "bot", bot)
    await save_user("1", "2020000001", "enc", Language.EN)
    await save_user("2", "2020000002", "enc", Language.EN)

    assert await announcements.announce_pending() == 1
    assert await has_seen_announcement("1", "urgent_v1") is False

    working = FakeBot()
    monkeypatch.setattr(announcements, "bot", working)
    assert await announcements.announce_pending() == 1
    assert [chat_id for chat_id, _, _ in working.sent] == ["1"]


# --- Scheduled announcements: optional start/end window and a "done" button ---

from datetime import datetime


class FakeClock:
    """Stands in for app.utils.timezone: a fixed Seoul "now"."""

    def __init__(self, moment: datetime):
        self.moment = moment

    def now(self) -> datetime:
        return self.moment


@pytest.fixture
def windowed(monkeypatch):
    monkeypatch.setattr(announcements, "SEND_DELAY_SECONDS", 0)
    monkeypatch.setattr(
        announcements,
        "ANNOUNCEMENTS",
        {
            "window_v1": {
                "text_key": "settings_header",
                "start": datetime(2026, 12, 13, 10, 0),
                "end": datetime(2026, 12, 14, 0, 0),
            }
        },
    )


@pytest.mark.asyncio
async def test_a_scheduled_announcement_waits_for_its_start(monkeypatch, windowed):
    bot = FakeBot()
    monkeypatch.setattr(announcements, "bot", bot)
    await save_user("1", "2020000001", "enc", Language.EN)

    monkeypatch.setattr(announcements, "timezone", FakeClock(datetime(2026, 12, 13, 9, 59)))
    assert await announcements.announce_pending() == 0
    assert await has_seen_announcement("1", "window_v1") is False

    monkeypatch.setattr(announcements, "timezone", FakeClock(datetime(2026, 12, 13, 10, 0)))
    assert await announcements.announce_pending() == 1

    # The next cycle, still inside the window, must stay quiet
    monkeypatch.setattr(announcements, "timezone", FakeClock(datetime(2026, 12, 13, 10, 30)))
    assert await announcements.announce_pending() == 0
    assert len(bot.sent) == 1


@pytest.mark.asyncio
async def test_a_scheduled_announcement_is_dropped_after_its_end(monkeypatch, windowed):
    """A bot that was down all day must not send "1 day left" on the last day."""
    bot = FakeBot()
    monkeypatch.setattr(announcements, "bot", bot)
    await save_user("1", "2020000001", "enc", Language.EN)

    monkeypatch.setattr(announcements, "timezone", FakeClock(datetime(2026, 12, 14, 0, 0)))
    assert await announcements.announce_pending() == 0
    assert bot.sent == []


@pytest.mark.asyncio
async def test_an_announcement_with_silences_offers_a_done_button(monkeypatch):
    monkeypatch.setattr(announcements, "SEND_DELAY_SECONDS", 0)
    monkeypatch.setattr(
        announcements,
        "ANNOUNCEMENTS",
        {"nag_v1": {"text_key": "settings_header", "silences": ("nag_v1_later",)}},
    )
    bot = FakeBot()
    monkeypatch.setattr(announcements, "bot", bot)
    await save_user("1", "2020000001", "enc", Language.EN)

    assert await announcements.announce_pending() == 1
    markup = bot.sent[0][2]
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert callbacks == ["announce_done_nag_v1"]


# --- The 2026 fall lecture evaluation campaign (temporary) ---

EVAL_KEYS = ("lecture_eval_2026_2", "lecture_eval_2026_2_d1", "lecture_eval_2026_2_d0")


@pytest.mark.parametrize(
    "moment, expected",
    [
        (datetime(2026, 12, 3, 12, 0), "lecture_eval_2026_2"),
        (datetime(2026, 12, 12, 23, 59), "lecture_eval_2026_2"),
        (datetime(2026, 12, 13, 9, 59), None),
        (datetime(2026, 12, 13, 10, 5), "lecture_eval_2026_2_d1"),
        (datetime(2026, 12, 14, 9, 59), None),
        (datetime(2026, 12, 14, 10, 5), "lecture_eval_2026_2_d0"),
        (datetime(2026, 12, 15, 0, 0), None),
    ],
)
@pytest.mark.asyncio
async def test_lecture_eval_messages_go_out_on_their_day(monkeypatch, moment, expected):
    monkeypatch.setattr(announcements, "SEND_DELAY_SECONDS", 0)
    monkeypatch.setattr(announcements, "timezone", FakeClock(moment))
    bot = FakeBot()
    monkeypatch.setattr(announcements, "bot", bot)
    await save_user("1", "2020000001", "enc", Language.EN)

    await announcements.announce_pending()

    sent_texts = [text for _, text, _ in bot.sent]
    if expected is None:
        assert sent_texts == []
    else:
        text_key = announcements.ANNOUNCEMENTS[expected]["text_key"]
        assert sent_texts == [Strings.get(text_key, Language.EN)]


@pytest.mark.parametrize("key", EVAL_KEYS)
@pytest.mark.parametrize("lang", list(Language))
def test_lecture_eval_texts_are_translated_and_dated(key, lang):
    text_key = announcements.ANNOUNCEMENTS[key]["text_key"]
    text = Strings.get(text_key, lang)

    assert text != text_key, f"{text_key} is missing for {lang}"
    assert "2026-12-14" in text or key.endswith("_d0")
    # The KLAS menu only exists in Korean, so the path stays Korean everywhere
    assert "수업평가" in text


@pytest.mark.parametrize("key", EVAL_KEYS)
def test_every_lecture_eval_message_silences_the_reminders(key):
    silences = set(announcements.ANNOUNCEMENTS[key]["silences"])
    assert {"lecture_eval_2026_2_d1", "lecture_eval_2026_2_d0"} <= silences


# --- Failure and concurrency cases (from the code review) ---

import asyncio
import logging


@pytest.mark.asyncio
async def test_a_failed_seen_write_does_not_repeat_the_send_every_cycle(
    monkeypatch, entry, caplog
):
    """The send went out but the "seen" row could not be written (locked DB, full disk)."""
    bot = FakeBot()
    monkeypatch.setattr(announcements, "bot", bot)
    await save_user("1", "2020000001", "enc", Language.EN)

    async def broken_mark(user_id, key):
        return False

    monkeypatch.setattr(announcements, "mark_announcement_seen", broken_mark)

    with caplog.at_level(logging.ERROR):
        await announcements.announce_pending()
    await announcements.announce_pending()
    await announcements.announce_pending()

    assert len(bot.sent) == 1
    assert any("urgent_v1" in r.message for r in caplog.records), "the failure must be logged"


class SlowBot(FakeBot):
    """Yields on every send, so two runs really interleave."""

    async def send_message(self, chat_id, text, reply_markup=None):
        await asyncio.sleep(0)
        await super().send_message(chat_id, text, reply_markup)


@pytest.mark.asyncio
async def test_overlapping_runs_send_each_announcement_once(monkeypatch, entry):
    """The startup task and the first notification cycle can run at the same time."""
    bot = SlowBot()
    monkeypatch.setattr(announcements, "bot", bot)
    for n in range(5):
        await save_user(str(n), f"202000000{n}", "enc", Language.EN)

    await asyncio.gather(announcements.announce_pending(), announcements.announce_pending())

    assert sorted(chat_id for chat_id, _, _ in bot.sent) == ["0", "1", "2", "3", "4"]


@pytest.mark.asyncio
async def test_a_window_that_closes_mid_run_stops_the_sends(monkeypatch, windowed):
    """A run that starts at 23:59 must not send "tomorrow is the last day" after midnight."""
    clock = FakeClock(datetime(2026, 12, 13, 23, 59, 59))
    monkeypatch.setattr(announcements, "timezone", clock)

    class MidnightBot(FakeBot):
        async def send_message(self, chat_id, text, reply_markup=None):
            await super().send_message(chat_id, text, reply_markup)
            clock.moment = datetime(2026, 12, 14, 0, 0)

    bot = MidnightBot()
    monkeypatch.setattr(announcements, "bot", bot)
    await save_user("1", "2020000001", "enc", Language.EN)
    await save_user("2", "2020000002", "enc", Language.EN)

    assert await announcements.announce_pending() == 1
    assert len(bot.sent) == 1


@pytest.mark.asyncio
async def test_marking_an_announcement_seen_twice_is_not_an_error(caplog):
    """The "already did it" tap and the send loop can both mark the same key."""
    await save_user("1", "2020000001", "enc", Language.EN)

    with caplog.at_level(logging.ERROR):
        assert await mark_announcement_seen("1", "urgent_v1") is True
        assert await mark_announcement_seen("1", "urgent_v1") is True

    assert await has_seen_announcement("1", "urgent_v1") is True
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
