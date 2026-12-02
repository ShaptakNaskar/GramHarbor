import argparse
import asyncio
import contextlib
import logging
import os
import signal

import aiohttp
from telethon import TelegramClient, events

from . import admin, automation, downloads, drive, files, fun, games, media, progress, settings, transfer
from .branding import Branding
from .config import Config, UserError, private_path
from .core import App
from .db import Database
from .providers import commands as content_commands
from .providers.manager import Manager, http_session


@contextlib.contextmanager
def session_lock(session):
    session.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_path(session.parent)
    lock_path = session.with_name(session.name + ".lock")
    private_path(lock_path)
    with lock_path.open("a+b") as lock:
        try:
            if os.name == "posix":
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise UserError("This session is already in use by GramHarbor.") from None
        yield


async def run(config, login=False, check=False):
    os.umask(0o077)
    state = config.state
    session = config.session
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    api_id = config.integer("TELEGRAM_API_ID", 0, 1, 2**31 - 1)
    api_hash = config.get("TELEGRAM_API_HASH")
    if not api_hash:
        raise UserError("Configure TELEGRAM_API_HASH in the private environment file.")
    with session_lock(session):
        client = TelegramClient(str(session), api_id, api_hash, flood_sleep_threshold=0,
                                catch_up=False, raise_last_call_error=True)
        db = None
        http = None
        content_http = None
        content = None
        workers = []
        try:
            if login:
                await client.start()
            else:
                await client.connect()
            account = await client.get_me()
            if account is None or account.bot:
                raise UserError("An authorized personal MTProto session is required. Run --login.")
            if check or login:
                print(f"Personal MTProto session authorized. Premium: {bool(account.premium)}.")
                return
            db = Database(state / "gramharbor.sqlite")
            app = App(config, db, client, account.id)
            app.owner_name = account.first_name or "Host"
            app.branding = Branding(app)
            admin.install(app)
            http = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True),
                                         timeout=aiohttp.ClientTimeout(total=20))
            content_http = http_session()
            app.content = content = Manager(config, content_http)
            downloads.install(app, http)
            transfer.install(app)
            drive.install(app)
            media.install(app)
            progress.install(app)
            files.install(app)
            settings.install(app)
            automation.install(app)
            fun.install(app)
            content_commands.install(app)
            app.background.append(content.background)

            async def puzzle_for(kind, query):
                return await content_commands.game_content(content, kind, query)

            games.install(app, puzzle_for)
            client.add_event_handler(app.route, events.NewMessage())
            for signum in (signal.SIGTERM, signal.SIGINT):
                with contextlib.suppress(NotImplementedError):
                    asyncio.get_running_loop().add_signal_handler(
                        signum, lambda: asyncio.ensure_future(client.disconnect())
                    )
            workers = [asyncio.create_task(app.queue()),
                       *(asyncio.create_task(worker()) for worker in app.background)]
            logging.getLogger(__name__).info("service_ready")
            await client.run_until_disconnected()
        finally:
            if db:
                workers.extend(app.running.values())
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            await client.disconnect()
            if http:
                await http.close()
            if content_http:
                await content_http.close()
            if content:
                content.cache.close()
            if db:
                db.connection.close()


async def prepare_content(config):
    os.umask(0o077)
    config.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    async with http_session() as session:
        manager = Manager(config, session)
        try:
            for name, result in (await manager.prepare()).items():
                print(f"{name}  {result}")
            if "scowl" in manager.enabled and not manager.cache.count("scowl"):
                raise UserError("SCOWL word pool unavailable. Check the dataset and retry.")
        finally:
            manager.cache.close()


def main():
    parser = argparse.ArgumentParser(prog="gramharbor")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--login", action="store_true", help="Authorize a personal account interactively")
    mode.add_argument("--check", action="store_true", help="Check authorization without sending messages")
    mode.add_argument("--prepare-content", action="store_true", help="Download and verify offline content datasets")
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    try:
        config = Config.load()
        if options.prepare_content:
            asyncio.run(prepare_content(config))
        else:
            asyncio.run(run(config, options.login, options.check))
    except KeyboardInterrupt:
        pass
    except UserError as error:
        parser.exit(1, f"{error}\n")
    except Exception as error:
        parser.exit(1, f"Startup failed ({type(error).__name__}).\n")


if __name__ == "__main__":
    main()