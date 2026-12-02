import logging
from enum import Enum

from sqlalchemy import delete, event, exists, literal, select, union_all, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession

from app.database.models import (
    AnnouncementSeen,
    Base,
    KlasSession,
    LibraryUser,
    NotificationState,
    SentNotification,
    User,
    UserSettings,
)
from app.strings import Language
from app.config import settings


def make_engine(url: str):
    """Build the async engine with the privacy settings the bot relies on.

    hide_parameters keeps bound values (encrypted passwords, phone numbers,
    student numbers) out of the text of a StatementError, which the handlers'
    error logs would otherwise copy. secure_delete makes SQLite overwrite
    deleted rows with zeros on every new connection; without it a deleted
    password stays readable in the file's free pages, which defeats
    "delete my data".
    """
    new_engine = create_async_engine(url, echo=False, hide_parameters=True)

    @event.listens_for(new_engine.sync_engine, "connect")
    def _set_secure_delete(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA secure_delete=ON")
        finally:
            cursor.close()

    return new_engine


# Create an async engine
engine = make_engine(settings.DATABASE_URL)

# Create an async session
AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)


# One-off fixes to rows already written, numbered from 1. create_all only ever
# adds tables, and a default changed in models.py reaches new rows alone, so
# anything that must change for existing users goes here. SQLite's own
# `user_version` counts how many have run, which is what makes each of them
# touch a database exactly once.
DATA_FIXES = (
    # 1: quiet hours used to open at 23:00. /settings only switches the window
    # on and off, so every 23 in the table is that old default and none is a
    # choice. Once rather than on every start, because the hour may yet become
    # something a user picks.
    "UPDATE user_settings SET quiet_start = 1 WHERE quiet_start = 23",
)


async def _apply_data_fixes(conn):
    applied = (await conn.exec_driver_sql("PRAGMA user_version")).scalar()
    for number, statement in enumerate(DATA_FIXES, start=1):
        if number > applied:
            await conn.exec_driver_sql(statement)
            await conn.exec_driver_sql(f"PRAGMA user_version = {number}")


async def init_db():
    """Initialize the database, creating all tables"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await _apply_data_fixes(conn)
    logging.info("Database initialized successfully")


async def save_user(user_id: str, username: str, encrypted_password: str, language: Language):
    """Save or update user in database"""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                user = await session.get(User, user_id)
                if user:
                    user.username = username
                    user.encrypted_password = encrypted_password
                else:
                    user = User(
                        user_id=user_id,
                        username=username,
                        encrypted_password=encrypted_password,
                        language=language.name,
                    )
                    session.add(user)
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error saving user: {e}")
                return False


async def set_user_language(user_id: str, language: str):
    async with AsyncSessionLocal() as session:
        async with session.begin():
            user = await session.get(User, user_id)
            if user:
                user.language = language
                await session.commit()
                return True
            return False


async def get_user_language(user_id: str):
    async with AsyncSessionLocal() as session:
        user = await session.get(User, user_id)
        if user and user.language:
            try:
                return Language[user.language]
            except (KeyError, ValueError):
                # Fallback for handling legacy language codes
                language_map = {"en": "EN", "ko": "KO", "ru": "RU"}
                if user.language in language_map:
                    return Language[language_map[user.language]]
                return Language.EN
        return None


async def get_user(user_id: str):
    """Get user from database"""
    async with AsyncSessionLocal() as session:
        try:
            user = await session.get(User, user_id)
            return user
        except SQLAlchemyError as e:
            logging.error(f"Error getting user: {e}")
            return None


async def get_all_users():
    """Get all users from database"""
    async with AsyncSessionLocal() as session:
        try:
            result = await session.execute(select(User))
            return result.scalars().all()
        except SQLAlchemyError as e:
            logging.error(f"Error getting all users: {e}")
            return []


async def delete_user(user_id: str):
    """Delete user from database. True when the row is gone, including when there was none."""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                user = await session.get(User, user_id)
                if user:
                    await session.delete(user)
                    await session.commit()
                    return True
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error deleting user: {e}")
                return False


async def save_library_user(
    user_id: str, username: str, encrypted_password: str, phone_number: str
):
    """Save or update library user in database"""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                user = await session.get(LibraryUser, user_id)
                if user:
                    user.username = username
                    user.encrypted_password = encrypted_password
                    user.phone_number = phone_number
                else:
                    user = LibraryUser(
                        user_id=user_id,
                        username=username,
                        encrypted_password=encrypted_password,
                        phone_number=phone_number,
                    )
                    session.add(user)
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error saving library user: {e}")
                return False


async def get_library_user(user_id: str):
    """Get library user from database"""
    async with AsyncSessionLocal() as session:
        try:
            user = await session.get(LibraryUser, user_id)
            return user
        except SQLAlchemyError as e:
            logging.error(f"Error getting library user: {e}")
            return None


async def get_all_library_users():
    """Get all library users from database"""
    async with AsyncSessionLocal() as session:
        try:
            result = await session.execute(select(LibraryUser))
            return result.scalars().all()
        except SQLAlchemyError as e:
            logging.error(f"Error getting all library users: {e}")
            return []


async def delete_library_user(user_id: str):
    """Delete library user from database. True when the row is gone, including when there was none."""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                user = await session.get(LibraryUser, user_id)
                if user:
                    await session.delete(user)
                    await session.commit()
                    return True
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error deleting library user: {e}")
                return False


async def get_sent_notifications(user_id: str) -> dict[str, set[str]]:
    """Every notification already delivered to this user, keyed by assignment."""
    async with AsyncSessionLocal() as session:
        try:
            result = await session.execute(
                select(SentNotification).where(SentNotification.user_id == user_id)
            )
            sent: dict[str, set[str]] = {}
            for row in result.scalars():
                sent.setdefault(row.assignment_key, set()).add(row.kind)
            return sent
        except SQLAlchemyError as e:
            logging.error(f"Error getting sent notifications: {e}")
            # An empty dict would look like "nothing was ever sent" and repeat
            # every notification; None tells the caller to skip this user.
            return None


_INSERT_SLICE = 200


class RecordResult(Enum):
    """What `record_sent_notifications` did, so the caller can tell a refusal
    worth retrying from a user who no longer exists."""

    RECORDED = "recorded"
    USER_GONE = "user_gone"
    FAILED = "failed"


async def record_sent_notifications(user_id: str, entries) -> RecordResult:
    """Mark (assignment_key, kind) pairs as delivered. Called after a send.

    A pair that is already stored, or listed twice, is skipped rather than
    failing the batch: the key is only (user, title, kind), so two same-titled
    assignments produce the same pair, and one rejected row used to make every
    later write fail with it.

    Rows are only written for a registered user. The check is part of the
    INSERT itself (`INSERT ... SELECT ... WHERE EXISTS`), because a separate
    SELECT and INSERT are not atomic under pysqlite: a user deleted in between
    would get assignment titles written back. USER_GONE means nothing was
    stored because the user is not registered, FAILED that the database
    refused (worth retrying).
    """
    if not entries:
        return RecordResult.RECORDED

    rows = list(dict.fromkeys((user_id, key, kind) for key, kind in entries))
    registered = exists().where(User.user_id == user_id)
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                inserted = 0
                # SQLite caps a compound SELECT at 500 terms, so a large
                # backlog (the seeding cycle) goes in slices. They share the
                # transaction, and each slice carries its own user check.
                for start in range(0, len(rows), _INSERT_SLICE):
                    candidates = union_all(
                        *(
                            select(
                                literal(row_user).label("user_id"),
                                literal(row_key).label("assignment_key"),
                                literal(row_kind).label("kind"),
                            )
                            for row_user, row_key, row_kind in rows[start : start + _INSERT_SLICE]
                        )
                    ).subquery()
                    result = await session.execute(
                        sqlite_insert(SentNotification)
                        .from_select(
                            ["user_id", "assignment_key", "kind"],
                            select(
                                candidates.c.user_id,
                                candidates.c.assignment_key,
                                candidates.c.kind,
                            ).where(registered),
                        )
                        .on_conflict_do_nothing()
                    )
                    inserted += result.rowcount
                # Nothing inserted is either "all of it was stored already" or
                # "no such user"; only the second is worth telling apart.
                if inserted == 0 and await session.get(User, user_id) is None:
                    logging.info(f"Not recording notifications for unregistered {user_id}")
                    return RecordResult.USER_GONE
                await session.commit()
                return RecordResult.RECORDED
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error recording sent notifications: {e}")
                return RecordResult.FAILED


async def prune_sent_notifications(user_id: str, current_keys) -> bool:
    """Drop rows for assignments KLAS no longer lists (submitted or expired)."""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                statement = delete(SentNotification).where(
                    SentNotification.user_id == user_id
                )
                if current_keys:
                    statement = statement.where(
                        SentNotification.assignment_key.not_in(list(current_keys))
                    )
                await session.execute(statement)
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error pruning sent notifications: {e}")
                return False


async def get_notification_state(user_id: str):
    """The user's notification bookkeeping row, created on first use.

    None when the database could not be read, and also when the user is not
    registered (nothing is created for them): callers skip such a user.
    """
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                state = await session.get(NotificationState, user_id)
                if state is None:
                    if await session.get(User, user_id) is None:
                        logging.info(f"Not creating notification state for unregistered {user_id}")
                        return None
                    state = NotificationState(
                        user_id=user_id,
                        seeded=False,
                        login_failures=0,
                        credentials_warned=False,
                    )
                    session.add(state)
                    await session.commit()
                return state
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error getting notification state: {e}")
                return None


async def update_notification_state(user_id: str, **fields) -> bool:
    """Set columns on the user's notification state row, creating it if needed.

    Only for a registered user: a cycle that was running while the user
    deleted their data would otherwise bring the row back (a `seeded=True`
    with no history would later announce everything as new). Answers False
    when nothing was written.
    """
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                state = await session.get(NotificationState, user_id)
                if state is None:
                    if await session.get(User, user_id) is None:
                        logging.info(f"Not writing notification state for unregistered {user_id}")
                        return False
                    state = NotificationState(user_id=user_id)
                    session.add(state)
                for name, value in fields.items():
                    setattr(state, name, value)
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error updating notification state: {e}")
                return False


async def delete_notification_data(user_id: str) -> bool:
    """Forget a user's notification history - part of /unregister."""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                await session.execute(
                    delete(SentNotification).where(
                        SentNotification.user_id == user_id
                    )
                )
                await session.execute(
                    delete(NotificationState).where(
                        NotificationState.user_id == user_id
                    )
                )
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error deleting notification data: {e}")
                return False


async def get_klas_session(user_id: str):
    """The user's kept KLAS session row, or None if there is none.

    Also None when the database could not be read; the caller then treats the
    user as having no session, which costs a login prompt and never a repeat
    of something already sent.
    """
    async with AsyncSessionLocal() as session:
        try:
            return await session.get(KlasSession, user_id)
        except SQLAlchemyError as e:
            logging.error(f"Error getting KLAS session: {e}")
            return None


async def update_klas_session(user_id: str, **fields) -> bool:
    """Set columns on the user's KLAS session row, creating it if needed.

    Only for a registered user, checked in the same transaction: a login or
    an operation that was running when the user deleted their data would
    otherwise create the row again - for a session, live credentials that
    nothing would ever clear. Answers False when nothing was written.
    """
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                if await session.get(User, user_id) is None:
                    logging.info(f"Not writing a KLAS session for unregistered {user_id}")
                    return False
                row = await session.get(KlasSession, user_id)
                if row is None:
                    row = KlasSession(user_id=user_id)
                    session.add(row)
                for name, value in fields.items():
                    setattr(row, name, value)
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error updating KLAS session: {e}")
                return False


async def update_current_klas_session(user_id: str, logged_in_at, **fields) -> bool:
    """Set columns only if the row still holds the login `logged_in_at` names.

    For writes made at the end of an operation that started earlier: in the
    meantime the user may have deleted their data, or approved a new login,
    and an unconditional write would bring back a deleted session or replace
    the newer one. Never inserts. Answers whether a row was changed.
    """
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                result = await session.execute(
                    update(KlasSession)
                    .where(
                        KlasSession.user_id == user_id,
                        KlasSession.logged_in_at == logged_in_at,
                        KlasSession.needs_login.is_(False),
                    )
                    .values(**fields)
                )
                await session.commit()
                return result.rowcount > 0
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error updating KLAS session: {e}")
                return False


async def delete_klas_session(user_id: str) -> bool:
    """Forget a user's kept KLAS session - part of /unregister."""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                await session.execute(
                    delete(KlasSession).where(KlasSession.user_id == user_id)
                )
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error deleting KLAS session: {e}")
                return False


async def get_user_settings(user_id: str):
    """The user's notification preferences, created with defaults on first use.

    None when the database could not be read, and also when the user is not
    registered (no row is created for them).
    """
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                settings_row = await session.get(UserSettings, user_id)
                if settings_row is None:
                    if await session.get(User, user_id) is None:
                        logging.info(f"Not creating settings for unregistered {user_id}")
                        return None
                    settings_row = UserSettings(user_id=user_id)
                    session.add(settings_row)
                    await session.commit()
                return settings_row
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error getting user settings: {e}")
                return None


async def update_user_settings(user_id: str, **fields) -> bool:
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                settings_row = await session.get(UserSettings, user_id)
                if settings_row is None:
                    settings_row = UserSettings(user_id=user_id)
                    session.add(settings_row)
                for name, value in fields.items():
                    setattr(settings_row, name, value)
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error updating user settings: {e}")
                return False


async def has_seen_announcement(user_id: str, key: str) -> bool:
    async with AsyncSessionLocal() as session:
        try:
            seen = await session.get(AnnouncementSeen, {"user_id": user_id, "key": key})
            return seen is not None
        except SQLAlchemyError as e:
            logging.error(f"Error reading announcement state: {e}")
            # Treat an unreadable row as seen: a repeated announcement is worse
            # than a missed one.
            return True


async def mark_announcement_seen(user_id: str, key: str) -> bool:
    """Record that a user has an announcement. True also when it was already recorded.

    Idempotent because two writers race for the same row: the send loop and the
    user's "already did it" tap. The second one is not an error.
    """
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                await session.execute(
                    sqlite_insert(AnnouncementSeen)
                    .values(user_id=user_id, key=key)
                    .on_conflict_do_nothing()
                )
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error marking announcement as seen: {e}")
                return False


async def delete_user_settings(user_id: str) -> bool:
    """Forget a user's preferences and announcement history - part of /unregister."""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            try:
                await session.execute(
                    delete(UserSettings).where(UserSettings.user_id == user_id)
                )
                await session.execute(
                    delete(AnnouncementSeen).where(AnnouncementSeen.user_id == user_id)
                )
                await session.commit()
                return True
            except SQLAlchemyError as e:
                await session.rollback()
                logging.error(f"Error deleting user settings: {e}")
                return False
